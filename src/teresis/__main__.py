"""Load the native commands without importing the SQLite CLI."""

import sys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["mmap"]:
        import argparse
        import os
        from . import mmap_cli

        parser = argparse.ArgumentParser(prog="teresis")
        parser.set_defaults(db=None, json=False)
        mmap_cli.add_parser(parser.add_subparsers(dest="cmd", required=True))
        try:
            status = mmap_cli.run(parser.parse_args(argv))
            sys.stdout.flush()
            return status
        except BrokenPipeError:
            with open(os.devnull, "wb") as devnull:
                os.dup2(devnull.fileno(), sys.stdout.fileno())
            return 0

    from .cli import main as cli_main
    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
