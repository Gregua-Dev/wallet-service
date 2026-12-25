from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import uuid
import sys

import psycopg
import pytest
import httpx
import time


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def stack(tmp_path_factory, request):
    project = "wallet-e2e-" + uuid.uuid4().hex
    config = tmp_path_factory.mktemp("stack") / "compose.yaml"
    source = (ROOT / "compose.yaml").read_text()
    for port in (8080, 8090):
        mapping = f'      - "127.0.0.1:{port}:{port}"'
        assert source.count(mapping) == 1
        source = source.replace(mapping, f'      - "127.0.0.1::{port}"')
    source = source.replace("  db:\n", '  db:\n    ports: ["127.0.0.1::5432"]\n', 1)
    # Share the built image, credentials and database across two distinct containers.
    services, backend = source.split("  wallet-service:\n")
    settings, volumes = backend.split("\nvolumes:")
    source = services + """  wallet-service:
    <<: *backend
    build: .

  wallet-second:
    <<: *backend

volumes:""" + volumes
    source = """x-backend: &backend
    image: ${COMPOSE_PROJECT_NAME}-backend
    pull_policy: never
""" + settings.replace("    build: .\n", "", 1) + "\n" + source
    env = dict(os.environ, COMPOSE_PROJECT_NAME=project, COMPOSE_FILE=str(config),
               POSTGRES_USER="e2e", POSTGRES_PASSWORD=uuid.uuid4().hex,
               POSTGRES_DB="wallet_e2e", DEMO_TOKEN_1="one", DEMO_TOKEN_2="two",
               MOCK_OPERATOR_TOKEN="operator", MOCK_WEBHOOK_SECRET="test_secret",
               MOCK_PUBLIC_URL="http://localhost:8090")
    # Keep relative build and bind paths rooted in the repository.
    sanitize = os.environ.get("WALLET_SANITIZERS") == "1"
    build = f"build: '{ROOT}'"
    if sanitize:
        build = f"build: {{context: '{ROOT}', target: sanitizers}}"
    config.write_text(source.replace("build: .", build)
                      .replace("./mock.py", str(ROOT / "mock.py"))
                      .replace("./operator.html", str(ROOT / "operator.html")))

    def compose(*args):
        return subprocess.check_output(["docker", "compose", *args], env=env,
                                       cwd=ROOT, timeout=300, text=True).strip()

    def address(service, port):
        host, number = compose("port", service, str(port)).split(":")
        assert host == "127.0.0.1"
        return int(number)

    def start():
        compose("up", "-d", "--wait", "--wait-timeout", "60")
        urls["api"] = f"http://127.0.0.1:{address('wallet-service', 8080)}/api"
        urls["second"] = f"http://127.0.0.1:{address('wallet-second', 8080)}/api"
        assert urls["api"] != urls["second"]
        urls["mock"] = f"http://127.0.0.1:{address('mock-stripe', 8090)}"

    def restart():
        compose("restart", "-t", "5", "wallet-service")
        start()

    @contextmanager
    def outage(service):
        assert service in ("db", "mock-stripe")
        compose("stop", "-t", "5", service)
        try:
            yield
        finally:
            compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", "60", service)
            if service == "db":
                db_options["port"] = address("db", 5432)
            else:
                urls["mock"] = f"http://127.0.0.1:{address('mock-stripe', 8090)}"
                deadline = time.monotonic() + 8
                while True:
                    try:
                        httpx.get(urls["mock"] + "/operator", timeout=1, trust_env=False).raise_for_status()
                        break
                    except httpx.TransportError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.1)

    compose("config", "-q")
    urls = {}
    try:
        subprocess.run(["sh", "scripts/db_init.sh"], cwd=ROOT, env=env,
                       check=True, timeout=100)
        compose("build", "wallet-service")
        start()
        db_options = dict(host="127.0.0.1", port=address("db", 5432),
                          dbname="wallet_e2e", user="e2e", password=env["POSTGRES_PASSWORD"],
                          connect_timeout=5, autocommit=True,
                          options="-c statement_timeout=6000")
        yield db_options, urls, restart, outage
    finally:
        failed = sys.exc_info()[0] is not None or request.session.testsfailed
        try:
            try:
                if sanitize:
                    containers = compose("ps", "-aq", "wallet-service", "wallet-second").split()
                    if containers:
                        subprocess.run(["sh", "tests/check-sanitizers.sh", *containers],
                                       cwd=ROOT, check=True)
            finally:
                compose("down", "-v", "-t", "3")
        except (OSError, subprocess.SubprocessError) as error:
            if sanitize or not failed:
                raise
            print(f"Cleanup failed for {project}: {error}", file=sys.stderr)


@pytest.fixture
def observer(stack):
    with psycopg.connect(**stack[0]) as connection:
        yield connection


@pytest.fixture(scope="session")
def outcomes(pytestconfig):
    pytestconfig.wallet_outcomes = {}
    return pytestconfig.wallet_outcomes


def pytest_terminal_summary(terminalreporter, config):
    counts = getattr(config, "wallet_outcomes", {})
    if counts:
        terminalreporter.section("Concurrent HTTP outcomes (barrier starts only)")
        for scenario, totals in counts.items():
            distribution = ", ".join(f"{key}={value}" for key, value in totals.items())
            terminalreporter.write_line(f"{scenario} (n={sum(totals.values())}): {distribution}")
