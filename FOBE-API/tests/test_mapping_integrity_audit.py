from mapping_integrity_audit import audit_records
from firestore_mapping_store import assignment_document_id, mapping_document_id


def test_audit_finds_legacy_duplicates_conflicts_and_orphan_reservations():
    first = mapping_document_id('black', 'g1'); second = mapping_document_id('black', 'g2')
    mappings = [(first, {'model_key': 'black', 'ifc_global_id': 'g1', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED'}),
                (second, {'model_key': 'black', 'ifc_global_id': 'g2', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED'}),
                ('bad', {'model_key': 'white', 'ifc_global_id': '', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED'})]
    reservations = [(assignment_document_id('black', 'item'), {'mapping_id': 'wrong', 'model_key': 'black', 'itemit_item_id': 'item'}), ('orphan', {})]
    result = audit_records(mappings, reservations)
    assert result['total_active_mappings'] == 3
    assert result['findings']['duplicate_asset_assignments'] == [[first, second]]
    assert set(result['findings']['conflicting_reservations']) == {first, second}
    assert result['findings']['invalid_references'] == ['bad']
    assert result['findings']['orphan_reservations'] == ['orphan']


def test_audit_respects_per_model_scope_and_finds_missing_reservations():
    rows = []
    for model in ('black', 'white'):
        rows.append((mapping_document_id(model, 'g'), {'model_key': model, 'ifc_global_id': 'g', 'itemit_item_id': 'same', 'mapping_status': 'CONFIRMED'}))
    result = audit_records(rows, [])
    assert not result['findings']['duplicate_asset_assignments']
    assert len(result['findings']['missing_reservations']) == 2
