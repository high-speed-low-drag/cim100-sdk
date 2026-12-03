"""Three-phase equivalents (`cim100.translators.approx`) against the numpy single-phase model.

The SWER isolating transformer of `test_opendss_single_phase` (HV winding between two phases, LV
phase A to earth, reactors on both sides, a tap) is solved by pandapower and PGM through the Dyn
bank equivalent and compared with the hand-built nodal model. AC exercises the Dyn5 mapping.
"""

import math
import warnings

import pytest

np = pytest.importorskip("numpy")

from cim100.translators import NonNativeTranslation, approx, warn_non_native
from cim100.translators.network import build_view
from tests.translators.test_opendss_single_phase import HV, network, numpy_solve

SOLVERS = []
if __import__("importlib").util.find_spec("pandapower"):
    SOLVERS.append("pandapower")
if __import__("importlib").util.find_spec("power_grid_model"):
    SOLVERS.append("pgm")


@pytest.mark.parametrize("solver", SOLVERS)
@pytest.mark.parametrize("tap_steps", [0, 2])
@pytest.mark.parametrize("hv_phases", ["AB", "BC", "AC"])
def test_isolating_transformer_equivalent_is_exact(solver, hv_phases, tap_steps):
    view = build_view(network(hv_phases, tap_steps), "t")
    with pytest.warns(NonNativeTranslation, match="Dyn bank"):
        res = approx.solve(view, solver)
    v, i_tx = numpy_solve(hv_phases, 1 + 0.025 * tap_steps)
    base = HV / math.sqrt(3)
    for k, ph in enumerate("ABC"):
        assert abs(res.voltages[("tn-H", ph)] - v[k]) / base < 1e-6
    assert abs(res.voltages[("tn-L", "A")] - v[3]) / base < 1e-6
    assert set(res.voltages) == {("tn-H", p) for p in "ABC"} | {("tn-L", "A")}
    for ph in hv_phases:
        k = "ABC".index(ph)
        assert abs(res.powers[("tx.t1", ph)] - v[k] * np.conj(i_tx[k])) < 5.0  # VA of ~130 kVA
    assert ("tx.t1", ({"A", "B", "C"} - set(hv_phases)).pop()) not in res.powers
    assert abs(res.powers[("tx.t2", "A")] - v[3] * np.conj(i_tx[3])) < 5.0
    assert res.info["approximation"] == "exact equivalent"


def test_warn_non_native_message():
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        msg = warn_non_native("X", "thing", "other thing", exact=False, items=list("gfedcba"))
    assert rec[0].category is NonNativeTranslation
    assert "APPROXIMATION" in msg and "[a, b, c, d, e, f ... (7 in total)]" in msg
