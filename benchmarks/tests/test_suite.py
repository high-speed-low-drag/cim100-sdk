"""The committed benchmark files are current and reproducible."""

import pytest

from cim100_benchmarks import suite
from cim100_benchmarks.cli import main
from cim100_benchmarks.feeders import FEEDERS


@pytest.mark.parametrize("fid", list(FEEDERS))
def test_network_xml_matches_builder(fid, tmp_path):
    fresh = suite.write_network(fid, tmp_path)
    committed = suite.feeder_dir(fid) / "network.xml"
    assert fresh.read_bytes() == committed.read_bytes(), "run `cim100-bench build`"


@pytest.mark.parametrize("fid", list(FEEDERS))
def test_reference_reproduces(fid):
    net = suite.read_network(fid)
    c = suite.check(fid, suite.solve_opendss(net, fid), net)
    assert c.passed, c.summary()


@pytest.mark.parametrize("fid", list(FEEDERS))
def test_reference_power_balance(fid):
    """Each bus balances per phase in the committed reference (KCL on per-conductor powers)."""
    from cim100.translators.topology import index_network

    net = suite.read_network(fid)
    ref = suite.read_reference(fid, net)
    idx = index_network(net)
    sums: dict = {}
    for (t, ph), s in ref.powers.items():
        key = (idx.terminal_nodes[t], ph)
        sums[key] = sums.get(key, 0) + s
    worst = max(abs(s) for s in sums.values())
    assert worst < 1e-2, worst  # VA


def test_cli_help():
    assert main([]) == 0


def test_run_solver_outcomes(tmp_path):
    o = suite.run_solver("b1", "pandapower", results=tmp_path)
    assert o.status == "pass", o.comparison.summary() if o.comparison else o.detail
    assert (tmp_path / "pandapower" / "b1.xml").exists()
    o = suite.run_solver("b2", "pandapower", results=tmp_path)
    assert o.status == "unsupported" and "three-phase" in o.detail


def test_run_pgm_outcomes(tmp_path):
    o = suite.run_solver("b1", "pgm", results=tmp_path)
    assert o.status == "pass", o.comparison.summary() if o.comparison else o.detail
    assert suite.run_solver("b2", "pgm", results=tmp_path).status == "unsupported"


def test_report_renders_matrix_and_reasons(tmp_path):
    from cim100_benchmarks.report import render

    outcomes = [suite.run_solver(f, "pgm", results=tmp_path) for f in ("b1", "b2")]
    md = render(outcomes)
    assert "| b1 | PASS |" in md and "| b2 | unsupported |" in md
    assert "b2 / pgm (unsupported): PGM: bus" in md
    assert "| b1 | pgm | " in md  # worst-difference row for the passing case
