"""Three-phase equivalents on the benchmark feeders (`cim100-bench approx`)."""

import warnings
from dataclasses import replace

import pytest
from cim100.translators import NonNativeTranslation, approx, opendss
from cim100.translators.compare import compare
from cim100.translators.network import build_view
from cim100.translators.topology import index_network

from cim100_benchmarks import suite
from cim100_benchmarks.approx_report import percent_stats, render


@pytest.mark.parametrize("solver", suite.APPROX_SOLVERS)
def test_swer_feeder_is_exact_through_equivalents(solver, tmp_path):
    o = suite.run_approx("b4", solver, results=tmp_path)
    assert o.status == "pass", o.comparison.summary()
    assert not any("APPROXIMATION" in n for n in o.notes)
    assert any("Dyn bank" in n for n in o.notes) and any("YNyn0 bank" in n for n in o.notes)
    assert (tmp_path / f"{solver}-approx" / "b4.xml").exists()


def test_ieee13_pgm_error_is_only_the_mean_regulator_tap():
    """With equal unit taps the B2 equivalent is exact in PGM."""
    net = suite.read_network("b2")
    view = build_view(net, "b2")
    regs = [t for t in view.transformers if t.single_phase]
    mean = sum(t.windings[1].tap for t in regs) / len(regs)
    view.transformers = [
        replace(t, windings=[t.windings[0], replace(t.windings[1], tap=mean)])
        if t.single_phase else t
        for t in view.transformers
    ]  # fmt: skip
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NonNativeTranslation)
        c = compare(opendss.solve(view), approx.solve(view, "pgm"), index_network(net))
    assert c.passed, c.summary()


@pytest.mark.parametrize("solver", suite.APPROX_SOLVERS)
def test_ieee13_is_flagged_approximate_and_close(solver, tmp_path):
    with pytest.warns(NonNativeTranslation, match="APPROXIMATION: the mean tap"):
        o = suite.run_approx("b2", solver, results=tmp_path)
    assert o.status == "fail"
    s = percent_stats(o.reference, o.candidate, index_network(suite.read_network("b2")))
    assert 0.5 < s.v_max < 2.0  # percent
    md = render([o])
    assert "approximate" in md and "Largest voltage differences" in md
