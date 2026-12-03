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
