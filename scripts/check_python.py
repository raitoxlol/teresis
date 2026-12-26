"""Run the Python CI suites on one Linux runner without changing test discovery."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

# These modules assert wall-clock budgets. Give them the runner to themselves.
TIMED = {"test_p4_core.py", "test_p5_core.py", "test_packet_properties.py", "test_integrity_bench.py"}


def run(args):
    return subprocess.run([sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
                           "discover", "-v", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def main():
    behavior = ["-s", "behavior", "-t", "."]
    tests = ["-s", "tests"]
    # unittest recurses into packages. Fall back to ordinary discovery if the
    # flat layout changes, so a new package or its load_tests hook is never lost.
    if any(Path("tests").glob("*/__init__.py")):
        jobs = [tests, behavior]
        timed = []
        workers = 1
    else:
        files = sorted(Path("tests").glob("test*.py"))
        if not files:
            raise SystemExit("No unit tests found")
        jobs = [behavior, *[tests + ["-p", f.name] for f in files if f.name not in TIMED]]
        timed = [tests + ["-p", f.name] for f in files if f.name in TIMED]
        workers = 4

    failed = False
    with ThreadPoolExecutor(max_workers=workers) as pool:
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
