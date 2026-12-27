"""Load the native commands without importing the SQLite CLI."""

import sys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--version"]:
        from . import __version__

        print(f"teresis {__version__}")
        return 0
    if argv and argv[0].startswith("agent"):
        from . import agent_cli

        if argv[0] in agent_cli.COMMANDS:
            return agent_cli.main(argv)

    if argv[:1] == ["hermes"]:
        from . import hermes_cli

        return hermes_cli.main(argv)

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

    if "ui" in argv or "recall" in argv or "doctor" in argv:
        from . import studio_cli

        if studio_cli.handles(argv):
            status = studio_cli.run_native(studio_cli.parse(argv))
            if status is not None:
                return status

    from .cli import main as cli_main
    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
