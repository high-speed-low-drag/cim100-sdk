"""``cim100-bench``: build the benchmark CIM files, produce references and check solvers."""

from __future__ import annotations

import argparse
import sys

from cim100_benchmarks import suite
from cim100_benchmarks.feeders import FEEDERS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cim100-bench", description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    for name, help_ in (
        ("build", "write feeders/<id>/network.xml from the builders"),
        ("reference", "solve network.xml in OpenDSS and write feeders/<id>/reference.xml"),
        ("check", "re-solve with OpenDSS and compare with the committed reference"),
    ):
        p = sub.add_parser(name, help=help_)
        p.add_argument("feeders", nargs="*", help=f"feeder ids (default: all of {list(FEEDERS)})")
    args = parser.parse_args(argv)
    if args.cmd is None:
        parser.print_help()
        return 0
    ids = args.feeders or list(FEEDERS)
    bad = [f for f in ids if f not in FEEDERS]
    if bad:
        parser.error(f"unknown feeder(s): {bad}")
    ok = True
    for fid in ids:
        if args.cmd == "build":
            print(f"{fid}: wrote {suite.write_network(fid)}")
        elif args.cmd == "reference":
            print(f"{fid}: wrote {suite.write_reference(fid)}")
        else:
            net = suite.read_network(fid)
            c = suite.check(fid, suite.solve_opendss(net, fid), net)
            print(c.summary(), end="\n\n")
            ok &= c.passed
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
