"""CIM -> Power Grid Model, cross-checked against the (independently verified) OpenDSS translator."""

import pytest

pytest.importorskip("power_grid_model")
pytest.importorskip("opendssdirect")

from cim100 import EnergyConsumer, LoadResponseCharacteristic
from cim100.translators import Unsupported, opendss
from cim100.translators import pgm as pgm_tr
from cim100.translators.compare import compare
from cim100.translators.network import build_view
from cim100.translators.topology import index_network
from tests.translators import test_opendss, test_pandapower


def _without(objs, mrid):
    for o in objs:
        if isinstance(o, EnergyConsumer) and o.mrid == mrid:
            o.in_service = False
    return objs


def _model(objs, model):
    z, i = (1.0, 0.0) if model == "Z" else (0.0, 1.0)
    lrc = LoadResponseCharacteristic(
        mrid=f"lrc-{model}", exponent_model=False, p_constant_power=0.0, q_constant_power=0.0,
        p_constant_impedance=z, q_constant_impedance=z, p_constant_current=i,
        q_constant_current=i,
    )  # fmt: skip
    for o in objs:
        if isinstance(o, EnergyConsumer) and o.in_service is not False:
            o.load_response = lrc
    return [*objs, lrc]


CASES = {
    "sequence lines, LV-first Dyn11 with tap, cap": lambda: _without(
        test_pandapower.network(), "dload"
    ),
    "constant impedance loads": lambda: _model(_without(test_pandapower.network(), "dload"), "Z"),
    "constant current loads": lambda: _model(_without(test_pandapower.network(), "dload"), "I"),
    "untransposed phase-matrix lines": lambda: _without(test_opendss.network(), "load-N2"),
}


@pytest.mark.parametrize("case", list(CASES))
def test_pgm_matches_opendss(case):
    objs = CASES[case]()
    ref = opendss.solve(build_view(objs, "t"))
    cand = pgm_tr.solve(build_view(objs, "t"))
    c = compare(ref, cand, index_network(objs))
    assert c.passed, c.summary()
    assert c.stats[0].worst < 1e-6


def test_unsupported_features_are_reported():
    with pytest.raises(Unsupported, match="delta-connected load"):
        pgm_tr.to_pgm(build_view(test_pandapower.network(), "t"))


def test_source_nominal_other_than_bus_base():
    objs = _without(test_pandapower.network(), "dload")
    for o in objs:
        if o.mrid == "src":
            o.nominal_voltage *= 1.05
    ref = opendss.solve(build_view(objs, "t"))
    c = compare(ref, pgm_tr.solve(build_view(objs, "t")), index_network(objs))
    assert c.passed, c.summary()
