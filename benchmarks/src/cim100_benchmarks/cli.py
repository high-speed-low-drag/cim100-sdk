"""``cim100-bench``: build the benchmark CIM files, produce references and check solvers."""

from __future__ import annotations

import argparse
import sys
import warnings

from cim100_benchmarks import suite
from cim100_benchmarks.feeders import FEEDERS


def _show_warning(message, category, filename, lineno, file=None, line=None) -> None:
    from cim100.translators import NonNativeTranslation

    if issubclass(category, NonNativeTranslation):
        print(f"WARNING (non-native translation) {message}", file=file or sys.stderr)
    else:
        _default_showwarning(message, category, filename, lineno, file, line)


_default_showwarning = warnings.showwarning


def main(argv: list[str] | None = None) -> int:
    warnings.showwarning = _show_warning
    parser = argparse.ArgumentParser(prog="cim100-bench", description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    for name, help_ in (
        ("build", "write feeders/<id>/network.xml from the builders"),
        ("reference", "solve network.xml in OpenDSS and write feeders/<id>/reference.xml"),
        ("check", "re-solve with OpenDSS and compare with the committed reference"),
    ):
        p = sub.add_parser(name, help=help_)
        p.add_argument("feeders", nargs="*", help=f"feeder ids (default: all of {list(FEEDERS)})")
    p = sub.add_parser("run", help="solve with each solver, write CIM results and compare")
    p.add_argument("feeders", nargs="*", help=f"feeder ids (default: all of {list(FEEDERS)})")
    p.add_argument("--solver", action="append", choices=suite.SOLVERS,
                   help="solver(s) to run (default: all)")  # fmt: skip
    sub.add_parser("report", help="run every solver on every feeder, write the report")
    sub.add_parser(
        "approx",
        help="run pandapower and PGM through three-phase equivalents on every feeder, write "
        "docs/APPROXIMATION_REPORT.md (always exits 0 unless a run errors)",
    )
    args = parser.parse_args(argv)
    if args.cmd == "approx":
        from cim100_benchmarks import approx_report

        outcomes = approx_report.run_all()
        print(f"wrote {approx_report.write_report(outcomes)}")
        for o in outcomes:
            print(f"{o.feeder} / {o.solver}: {o.status}")
        return 0 if all(o.status != "error" for o in outcomes) else 1
    if args.cmd == "report":
        from cim100_benchmarks.report import write_report

        outcomes = [suite.run_solver(f, s) for f in FEEDERS for s in suite.SOLVERS]
        print(f"wrote {write_report(outcomes)}")
        for o in outcomes:
            print(f"{o.feeder} / {o.solver}: {o.status}")
        return 0 if all(o.status in ("pass", "unsupported") for o in outcomes) else 1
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
        elif args.cmd == "run":
            for solver in args.solver or suite.SOLVERS:
                o = suite.run_solver(fid, solver)
                print(f"## {fid} / {solver}: {o.status.upper()}")
                if o.comparison is not None:
                    print(o.comparison.summary())
                if o.detail:
                    print(o.detail)
                print()
                ok &= o.status in ("pass", "unsupported")  # unsupported is not a failure
        else:
            net = suite.read_network(fid)
            c = suite.check(fid, suite.solve_opendss(net, fid), net)
            print(c.summary(), end="\n\n")
            ok &= c.passed
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
