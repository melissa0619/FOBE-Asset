from mapping_integrity_audit import audit_records
from firestore_mapping_store import global_assignment_document_id, mapping_document_id
from mapping_schema import to_v2


def test_audit_finds_legacy_duplicates_conflicts_and_orphan_reservations():
    first = mapping_document_id('black', 'g1'); second = mapping_document_id('black', 'g2')
    mappings = [(first, {'model_key': 'black', 'ifc_global_id': 'g1', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED'}),
                (second, {'model_key': 'black', 'ifc_global_id': 'g2', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED'}),
                ('bad', {'model_key': 'white', 'ifc_global_id': '', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED'})]
    reservations = [(global_assignment_document_id('item'), {'mapping_id': 'wrong', 'model_key': 'black', 'itemit_item_id': 'item'}), ('orphan', {})]
    result = audit_records(mappings, reservations)
    assert result['total_active_mappings'] == 3
    assert result['findings']['duplicate_asset_assignments'] == [[first, second]]
    assert set(result['findings']['conflicting_reservations']) == {first, second}
    assert result['findings']['invalid_references'] == ['bad']
    assert result['findings']['orphan_reservations'] == ['orphan']


def test_audit_detects_cross_model_duplicates_with_legacy_and_v2_mappings():
    rows = []
    for model in ('black', 'white'):
        row = {'model_key': model, 'ifc_global_id': 'g', 'itemit_item_id': 'same', 'mapping_status': 'CONFIRMED'}
        rows.append((mapping_document_id(model, 'g'), to_v2(row) if model == 'white' else row))
    result = audit_records(rows, [])
    assert result['findings']['duplicate_asset_assignments'] == [[row[0] for row in rows]]
    assert len(result['findings']['missing_reservations']) == 2


def test_audit_flags_old_scoped_reservation_as_orphan():
    mid = mapping_document_id('black', 'g')
    row = {'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'item', 'mapping_status': 'CONFIRMED'}
    result = audit_records([(mid, row)], [('a1_old', {'mapping_id': mid})])
    assert result['findings']['missing_reservations'] == [mid]
    assert result['findings']['orphan_reservations'] == ['a1_old']
