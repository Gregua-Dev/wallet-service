"""Wait for the published backend port while Docker still reports a live process."""
import subprocess
import sys
import time


def wait_ready(container, url, timeout=30):
    deadline = time.monotonic() + timeout
    last = "no response"
    while time.monotonic() < deadline:
        state = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.State.Status}} exit={{.State.ExitCode}}", container],
            text=True, timeout=min(3, deadline - time.monotonic())).strip()
        if not state.startswith("running "):
            raise RuntimeError(f"{container}: {state}, last probe: {last}")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        probe = subprocess.run(
            ["curl", "-sS", "--max-time", str(min(4, remaining)), "-o", "/dev/null",
             "-w", "%{http_code}", url + "/health/ready"],
            text=True, capture_output=True)
        if probe.returncode == 0 and probe.stdout == "200":
            return
        last = f"curl={probe.returncode} HTTP={probe.stdout} {probe.stderr.strip()}"
        print(f"{container}: {last}", file=sys.stderr)
        time.sleep(max(0, min(0.5, deadline - time.monotonic())))
    raise TimeoutError(f"{container} not ready after {timeout}s: {last}")


if __name__ == "__main__":
    wait_ready(*sys.argv[1:])
