"""Run the Python CI suites on one Linux runner without changing test discovery."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

# These modules assert wall-clock budgets. Give them the runner to themselves.
TIMED = {
    "test_agent_models.py", "test_hermes_isolation.py", "test_hermes_native.py",
    "test_integrity_bench.py", "test_lab_resilience.py", "test_p4_core.py",
    "test_p5_core.py", "test_packet_properties.py", "test_r3_forget_rank.py",
}


def run(args):
    return subprocess.run([sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
                           "discover", "-v", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def main():
    suites = {"tests": ["-s", "tests"], "behavior": ["-s", "behavior", "-t", "."]}
    jobs, timed = [], []
    # unittest recurses into packages. Fall back to ordinary discovery if the
    # flat layout changes, so a new package or its load_tests hook is never lost.
    if any(path for root in suites for path in Path(root).glob("*/__init__.py")):
        timed = list(suites.values())
    else:
        for root, args in suites.items():
            files = sorted(Path(root).glob("test*.py"))
            if not files:
                raise SystemExit(f"No tests found in {root}")
            for path in files:
                group = timed if path.name in TIMED else jobs
                group.append(args + ["-p", path.name])

    failed = False
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(run, jobs):
            sys.stdout.buffer.write(result.stdout)
            failed |= result.returncode != 0
    for args in timed:
        result = run(args)
        sys.stdout.buffer.write(result.stdout)
        failed |= result.returncode != 0
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
