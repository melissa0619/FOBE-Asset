from copy import deepcopy

from mapping_change_detection import compare_sources, source_revision


def test_detects_changes_without_mutating_baseline():
    baseline = {"ifc": {"name": "Desk"}, "itemit": {"name": "Old", "location": "A"}}
    original = deepcopy(baseline)
    result = compare_sources(baseline, {"ifc": {"name": "Desk"}, "itemit": {"name": "New", "location": "B"}}, {"ifc": True, "itemit": True})
    assert result["status"] == "PENDING_VERIFICATION"
    assert {change["field"] for change in result["changes"]} == {"name", "current_location"}
    assert baseline == original


def test_absence_requires_successful_complete_source_read():
    baseline = {"ifc": {"name": "Desk"}, "itemit": {"name": "Monitor"}}
    latest = {"ifc": None, "itemit": None}
    # A complete itemit source can still establish its own deletion while IFC
    # is unavailable; the availability warning is retained separately.
    partial = compare_sources(baseline, latest, {"ifc": False, "itemit": True})
    assert partial["status"] == "ITEMIT_DELETED" and partial["unavailable"] == ["ifc"]
    assert compare_sources(baseline, latest, {"ifc": True, "itemit": True})["status"] == "BOTH_DELETED"


def test_missing_baseline_and_restoration_require_review():
    latest = {"ifc": {"name": "Desk"}, "itemit": {"name": "Monitor"}}
    available = {"ifc": True, "itemit": True}
    assert compare_sources(None, latest, available)["status"] == "BASELINE_REQUIRED"
    assert compare_sources(latest, latest, available, "IFC_DELETED")["status"] == "PENDING_VERIFICATION"
    assert compare_sources(latest, latest, available)["status"] == "VERIFIED"


def test_revision_is_stable_and_changes_when_sources_change():
    assert source_revision({'a': 1, 'b': 2}) == source_revision({'b': 2, 'a': 1})
    assert source_revision({'a': 1}) != source_revision({'a': 2})

def test_further_changes_remain_compared_to_last_verified_snapshot():
    baseline = {'ifc': {'ifc_description': None}, 'itemit': {'serial': 'old'}}
    available = {'ifc': True, 'itemit': True}
    first = compare_sources(baseline, {'ifc': {'ifc_description': 'first'}, 'itemit': {'serial': 'old'}}, available)
    latest = compare_sources(baseline, {'ifc': {'ifc_description': 'second'}, 'itemit': {'serial': 'new'}}, available, first['status'])
    changes = {(row['source'], row['field']): (row['previous'], row['latest']) for row in latest['changes']}
    assert changes == {('ifc', 'ifc_description'): (None, 'second'), ('itemit', 'serial'): ('old', 'new')}
    assert baseline == {'ifc': {'ifc_description': None}, 'itemit': {'serial': 'old'}}
