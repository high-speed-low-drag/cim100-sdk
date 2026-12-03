"""``cim100-bench`` command line (subcommands are added milestone by milestone)."""

import argparse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cim100-bench", description=__doc__)
    parser.add_subparsers(dest="cmd")
    args = parser.parse_args(argv)
    if args.cmd is None:
        parser.print_help()
    return 0
