"""Isolated HTTP load benchmark. Requires Node, Docker Compose and psycopg 3."""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import select
import subprocess
import threading
import time
import uuid

import psycopg
from observer import activity, calibrate, sessions

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("output", type=Path)
parser.add_argument("--replicas", type=int, nargs="+", choices=(1, 2), default=[1, 2])
parser.add_argument("--profiles", nargs="+", default=["soak", "load", "stress", "spike"],
                    choices=["soak", "load", "stress", "spike"])
parser.add_argument("--modes", nargs="+", choices=("read", "single", "split"),
                    default=["read", "single", "split"])
parser.add_argument("--stress-clients", type=int, nargs="+", choices=(100, 250, 500, 1000),
                    default=[100, 250, 500, 1000])
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=False)
env = dict(os.environ, COMPOSE_PROJECT_NAME="wallet-load-" + uuid.uuid4().hex,
           COMPOSE_FILE=str(HERE / "compose.yaml"), POSTGRES_USER="load",
           POSTGRES_DB="wallet_load", POSTGRES_PASSWORD=uuid.uuid4().hex)


def compose(*args, sql=None):
    return subprocess.check_output(["docker", "compose", *args], env=env, cwd=ROOT,
                                   input=sql, text=True, timeout=300).strip()


def port(service, target, index=1):
    host, number = compose("port", "--index", str(index), service, str(target)).split(":")
    assert host == "127.0.0.1"
    return int(number)


def save(name, row):
    with (args.output / name).open("a") as out:
        print(json.dumps(row), file=out)


def monitor(container, samples):
    script = """while true; do
        read name cpu rest < /sys/fs/cgroup/cpu.stat
        read ram < /sys/fs/cgroup/memory.current
        echo "$cpu $ram"
        sleep 1
    done"""
    proc = subprocess.Popen(["docker", "exec", container, "sh", "-c", script],
                            text=True, stdout=subprocess.PIPE)

    def read():
        previous = None
        for line in proc.stdout:
            cpu, ram = map(int, line.split())
            now = time.time()
            if previous:
                ts, used = previous
                samples.append((now, (cpu-used)/(now-ts)/10000, ram/1048576))
            previous = now, cpu

    threading.Thread(target=read, daemon=True).start()
    return proc


def percentiles(values):
    data = sorted(values)
    return [round(data[math.ceil(p*len(data))-1], 3) for p in (.5, .95, .99)] if data else []


def summarize(buckets, duration):
    http, codes = Counter(), Counter()
    all_times, successes = [], []
    for item in buckets:
        http.update(item["http"])
        codes.update(item["codes"])
        all_times.extend(item["all"])
        successes.extend(item["ok"])
    return dict(seconds=round(duration, 3), rps=round(len(all_times)/duration, 2),
                good_rps=round(len(successes)/duration, 2), http=http, codes=codes,
                latency_ms=percentiles(all_times), ok_ms=percentiles(successes))


def tcp_stats(ports):
    values = {}
    for index, _ in enumerate(ports, 1):
        output = compose("exec", "-T", "--index", str(index), "wallet-service",
                         "cat", "/proc/net/snmp", "/proc/net/netstat").splitlines()
        for header, line in zip(output[::2], output[1::2]):
            for name, value in zip(header.split()[1:], line.split()[1:]):
                if name in ("OutRsts", "EstabResets", "ListenOverflows", "ListenDrops",
                            "TCPAbortOnData", "TCPAbortOnClose", "TCPAbortOnMemory"):
                    values[f"api{index}_{name}"] = int(value)
    return values


def phase(db, ports, streams, profile, mode, clients, seconds):
    label = dict(replicas=len(ports), profile=profile, mode=mode, clients=clients)
    print(time.strftime("%FT%T"), label, flush=True)
    size = 0 if mode == "read" else (400000 if profile == "soak" else 30000)
    # The seed is a multi-statement script. Only the local integer fixture size varies.
    db.execute((HERE / "seed.sql").read_text().replace("%s::int", str(size)))
    connections = []
    tcp_start = tcp_stats(ports)
    before = sessions(db)
    next_sample = time.monotonic()
    start = time.time()
    with subprocess.Popen(["node", str(HERE / "client.mjs"), mode, str(clients),
                           str(seconds), *map(str, ports)], stdout=subprocess.PIPE, text=True) as proc:
        while proc.poll() is None:
            total, active = activity(db)
            connections.append((time.time(), total, active))
            next_sample += .025
            time.sleep(max(0, next_sample - time.monotonic()))
            if time.time() > start + seconds + 15:
                proc.kill()
                raise TimeoutError(label)
            if proc.stdout in select.select([proc.stdout], [], [], 0)[0]:
                break
        result = json.loads(proc.communicate(timeout=10)[0])
        assert proc.returncode == 0
    end = time.time()
    buckets = result["buckets"]
    summary = summarize(buckets.values(), result["elapsed"])
    after = sessions(db)
    # Downsample the same stream to expose the sensitivity to polling cadence.
    coarse = []
    for sample in connections:
        if not coarse or sample[0] - coarse[-1][0] >= .249:
            coarse.append(sample)
    row = dict(**label, **summary, start=start, end=end,
               pg_observed_max=max(x[1] for x in connections),
               active_observed_max=max(x[2] for x in connections),
               pg_actual_peak=None, pg_samples=len(connections),
               pg_coarse_max=max(x[1] for x in coarse), pg_coarse_samples=len(coarse),
               sessions_before=before, sessions_after=after, sessions_delta=after-before)
    tcp_end = tcp_stats(ports)
    row["tcp_delta"] = {k: v - tcp_start[k] for k, v in tcp_end.items()}
    assert len(result["errors"]) == row["http"].get("transport", 0)
    for error in result["errors"]:
        save("errors.jsonl", dict(**label, **error))
    # Reused sessions can serve the entire phase without any new logins.
    idle, unfinished = db.execute("""
        SELECT count(*) FILTER (WHERE state='idle'), count(*) FILTER (WHERE state<>'idle')
        FROM pg_stat_activity WHERE datname=current_database() AND application_name='wallet-worker'
    """).fetchone()
    row["idle_workers"] = idle
    assert unfinished == 0 and idle <= 4 * len(ports), row
    assert after >= before and (after > before or idle > 0), row
    for name, samples in streams.items():
        subset = [v for v in samples if start <= v[0] <= end]
        assert subset, f"Missing cgroup samples for {name}"
        for j, metric in enumerate(("cpu", "mib"), 1):
            values = [v[j] for v in subset]
            row[name+"_"+metric] = [round(sum(values)/len(values), 2), round(max(values), 2)] if values else []
        save("samples.jsonl", dict(**label, service=name, samples=subset))
    save("samples.jsonl", dict(**label, service="connections", samples=connections))
    for key, bucket in buckets.items():
        save("windows.jsonl", dict(**label, offset=int(key)*10, targets=bucket["targets"],
                                   **summarize([bucket], min(10, seconds-int(key)*10))))
    compose("exec", "-T", "db", "psql", "-X", "-U", "load", "-d", "wallet_load",
            "-v", "ON_ERROR_STOP=1", "-f", "-", sql=(ROOT/"db/audit.sql").read_text())
    actual = dict(db.execute("SELECT kind, count(*) FROM ledger_entries GROUP BY kind").fetchall())
    row["effects"] = actual
    row["balances"] = db.execute("SELECT balance_cents FROM wallets ORDER BY user_id").fetchall()
    codes = row["codes"]
    assert actual.get("PURCHASE", 0) == codes.get("PAID", 0), row
    assert actual.get("REFUND", 0) == codes.get("CANCELED", 0), row
    assert actual["TOPUP"] == 2
    assert row["http"].get("200", 0) > 0, row
    if profile == "recovery":
        assert set(row["http"]) == {"200"}, row
    row["audit"] = "passed"
    save("phases.jsonl", row)
    print(summary, flush=True)


def run(n):
    compose("up", "-d", "--wait", "--wait-timeout", "60", "--scale", f"wallet-service={n}")
    ports = [port("wallet-service", 8080, i+1) for i in range(n)]
    assert len(set(ports)) == n
    containers = ["db"] + [f"api{i+1}" for i in range(n)]
    ids = [compose("ps", "-q", "db")] + compose("ps", "-q", "wallet-service").splitlines()
    streams = {name: [] for name in containers}
    assert len(ids) == len(containers)
    processes = [monitor(cid, streams[name]) for name, cid in zip(containers, ids)]
    try:
        with psycopg.connect(**options) as db:
            assert db.info.dbname == "wallet_load"

            def measure(*params):
                phase(db, ports, streams, *params)

            if "soak" in args.profiles:
                measure("soak", "mixed", 10, 600)
                measure("recovery", "mixed", 1, 3)
            for mode in args.modes:
                if "load" in args.profiles:
                    for clients in (1, 10, 25, 50):
                        measure("load", mode, clients, 5)
                if "stress" in args.profiles:
                    for clients in args.stress_clients:
                        measure("stress", mode, clients, 5)
                    measure("recovery", mode, 1, 3)
                if "spike" in args.profiles:
                    measure("baseline", mode, 10, 3)
                    measure("spike", mode, 1000, 4)
                    measure("recovery", mode, 10, 4)
    finally:
        for proc in processes:
            proc.terminate()
            proc.wait(timeout=5)


try:
    compose("config", "-q")
    subprocess.run(["sh", "scripts/db_init.sh"], env=env, cwd=ROOT, timeout=120, check=True)
    options = dict(host="127.0.0.1", port=port("db", 5432), user="load",
                   password=env["POSTGRES_PASSWORD"], dbname="wallet_load",
                   autocommit=True, connect_timeout=5, options="-c statement_timeout=60000")
    control = calibrate(options)
    save("control.jsonl", control)
    print("observer control", control, flush=True)
    compose("build", "wallet-service")
    for replicas in args.replicas:
        run(replicas)
finally:
    try:
        with (args.output / "containers.log").open("w") as log:
            subprocess.run(["docker", "compose", "logs", "--no-color", "--timestamps"],
                           cwd=ROOT, env=env, text=True, stdout=log, timeout=60, check=True)
        for cid in compose("ps", "-a", "-q").splitlines():
            state = json.loads(subprocess.check_output(
                ["docker", "inspect", "--format", "{{json .State}}", cid], text=True, timeout=10))
            save("containers.jsonl", dict(id=cid, status=state["Status"], oom=state["OOMKilled"],
                                         restarts=int(subprocess.check_output(
                                             ["docker", "inspect", "--format", "{{.RestartCount}}", cid], timeout=10))))
    finally:
        compose("down", "-v", "-t", "3")
