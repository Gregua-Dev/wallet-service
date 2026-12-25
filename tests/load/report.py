"""Export machine-readable measurements to a flat spreadsheet-friendly CSV."""
import csv
import json
from pathlib import Path
import sys

directory = Path(sys.argv[1])


def flatten(row):
    result = {key: row[key] for key in ("replicas", "profile", "mode", "clients", "seconds",
                                        "rps", "good_rps", "pg_observed_max", "active_observed_max",
                                        "pg_actual_peak", "pg_samples", "pg_coarse_max", "pg_coarse_samples",
                                        "sessions_before", "sessions_after", "sessions_delta", "audit")}
    result["idle_workers"] = row.get("idle_workers")
    result.update(row["tcp_delta"])
    for key in ("http", "codes", "effects"):
        result.update({key + "_" + name: n for name, n in row[key].items()})
    for key in ("latency_ms", "ok_ms"):
        for percentile, ms in zip(("p50", "p95", "p99"), row[key]):
            result[key + "_" + percentile] = ms
    for name in ("api1", "api2", "db"):
        for metric in ("cpu", "mib"):
            key = name + "_" + metric
            for stat, value in zip(("mean", "max"), row.get(key, [])):
                result[key + "_" + stat] = value
    total = sum(row["http"].values())
    result["requests"] = total
    result["busy_pct"] = round(100 * row["codes"].get("DB_BUSY", 0) / total, 3)
    return result


rows = [flatten(json.loads(line)) for line in (directory / "phases.jsonl").read_text().splitlines()]
columns = dict.fromkeys(key for row in rows for key in row)
with (directory / "metrics.csv").open("w", newline="") as out:
    writer = csv.DictWriter(out, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        for key in columns:
            if key.startswith(("http_", "codes_", "effects_")):
                row.setdefault(key, 0)
        writer.writerow(row)

print("Phases:", len(rows), "Requests:", sum(row["requests"] for row in rows))
for row in rows:
    print(row["replicas"], row["profile"], row["mode"], row["clients"],
          row["good_rps"], row["busy_pct"], row.get("ok_ms_p99"), row["audit"])


def format_result(row):
    codes = row.get("http_200", 0), row.get("http_503", 0), row.get("http_transport", 0)
    latency = "/".join(str(row.get("ok_ms_" + p, "—")) for p in ("p50", "p95", "p99"))
    return (f"{row['rps']:.1f} | {row['good_rps']:.1f} | {latency} | "
            f"{codes[0]}/{codes[1]}/{codes[2]} | {row['busy_pct']:.2f}% | {row['pg_observed_max']}/{row['pg_coarse_max']} | "
            f"{row['sessions_delta']} | неизвестен")


with (directory / "summary.md").open("w") as out:
    print("# HTTP-нагрузка wallet", file=out)
    print(f"\nФаз с пройденным SQL-аудитом — {len(rows)}. "
          f"Всего попыток — {sum(row['requests'] for row in rows)}.", file=out)
    print("\nЗадержки указаны для HTTP 200 в мс. Колонки PostgreSQL показывают "
          "наблюдаемые максимумы по замерам 25/250 мс, дельту сессий и фактический пик. Полная выборка кодов, "
          "ресурсов и задержек содержится в metrics.csv.", file=out)
    for replicas in sorted({r["replicas"] for r in rows}):
        print(f"\n## Экземпляров backend — {replicas}\n", file=out)
        print("| Профиль | Сценарий | Клиенты | RPS | 200/с | p50/p95/p99 | 200/503/транспорт | DB_BUSY | PG 25/250 мс | Δ сессий | Фактический пик |", file=out)
        print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|", file=out)
        for row in rows:
            if row["replicas"] == replicas:
                print(f"| {row['profile']} | {row['mode']} | {row['clients']} | {format_result(row)} |", file=out)
