"""read_cimxml(context=...): references resolve into objects read earlier (SV -> EQ/TP)."""

import io

from cim100 import BaseVoltage, SinglePhaseKind, SvVoltage, TopologicalNode
from cim100.serialization import read_cimxml, to_cimxml_string


def _network():
    bv = BaseVoltage(mrid="bv-11", nominal_voltage=11000.0)
    return [bv, TopologicalNode(mrid="tn-1", name="N1", base_voltage=bv)]


def _sv_doc(tn):
    svs = [
        SvVoltage(v=6350.0 + i, angle=-120.0 * i, phase=ph, topological_node=tn)
        for i, ph in enumerate((SinglePhaseKind.A, SinglePhaseKind.B, SinglePhaseKind.C))
    ]
    text = to_cimxml_string(svs, include_reachable=False, external_references=True)
    for sv in svs:  # detach so the network is clean before reading back
        sv.topological_node = None
    return text


def test_sv_document_alone_has_dangling_references():
    net = _network()
    doc = read_cimxml(io.StringIO(_sv_doc(net[1])))
    assert len(doc.dangling) == 3
    assert all(sv.topological_node is None for sv in doc.objects)


def test_context_resolves_references_both_ways():
    net = read_cimxml(io.StringIO(to_cimxml_string(_network())))
    tn = net.by_id["tn-1"]
    sv = read_cimxml(io.StringIO(_sv_doc(tn)), context=net)
    assert sv.dangling == [] and sv.warnings == []
    assert len(sv.objects) == 3  # referenced context objects are not listed
    assert all(o.topological_node is tn for o in sv.objects)
    assert {o.phase for o in tn.sv_voltage} == {
        SinglePhaseKind.A, SinglePhaseKind.B, SinglePhaseKind.C}
    assert sorted(o.v for o in tn.sv_voltage) == [6350.0, 6351.0, 6352.0]


def test_context_as_object_list_and_merge():
    objs = _network()
    tn = objs[1]
    text = to_cimxml_string([TopologicalNode(mrid="tn-1", name="renamed")], include_reachable=False)
    doc = read_cimxml(io.StringIO(text), context=objs)
    assert doc.objects == [tn] and tn.name == "renamed"


def test_external_references_off_by_default():
    tn = _network()[1]
    sv = SvVoltage(v=1.0, topological_node=tn)
    assert "TopologicalNode" not in to_cimxml_string([sv], include_reachable=False)
    assert 'rdf:resource="#_tn-1"' in to_cimxml_string(
        [sv], include_reachable=False, external_references=True)


def test_generated_ids_never_match_across_documents():
    """Objects without an mrid get local ids (gen0, ...) in both documents: they must not merge."""
    from cim100 import PhaseImpedanceData

    objs = [*_network(), PhaseImpedanceData(row=1, column=1, r=0.1)]
    net = read_cimxml(io.StringIO(to_cimxml_string(objs)))
    pid = next(o for o in net.objects if isinstance(o, PhaseImpedanceData))
    sv = read_cimxml(io.StringIO(_sv_doc(net.by_id["tn-1"])), context=net)
    assert len(sv.objects) == 3 and all(isinstance(o, SvVoltage) for o in sv.objects)
    assert pid.r == 0.1 and pid.row == 1


def test_context_type_clash_reads_new_object():
    objs = _network()
    text = to_cimxml_string([BaseVoltage(mrid="tn-1", nominal_voltage=1.0)], include_reachable=False)
    doc = read_cimxml(io.StringIO(text), context=objs)
    assert isinstance(doc.objects[0], BaseVoltage) and doc.objects[0] is not objs[1]
    assert any("context" in w for w in doc.warnings)


def test_external_reference_clash_and_missing_mrid():
    import pytest

    from cim100 import PerLengthPhaseImpedance, PhaseImpedanceData

    sv = SvVoltage(v=1.0, topological_node=_network()[1])  # links to mrid "tn-1"
    with pytest.raises(ValueError, match="clashes"):
        to_cimxml_string([sv, BaseVoltage(mrid="tn-1")], include_reachable=False,
                         external_references=True)
    pli = PerLengthPhaseImpedance(mrid="pli")
    PhaseImpedanceData(phase_impedance=pli)  # outside the written set and without an mrid
    with pytest.warns(UserWarning, match="no mrid"):
        to_cimxml_string([pli], include_reachable=False, external_references=True,
                         write_both_ends=True)
