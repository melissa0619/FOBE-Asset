import main as api


def test_public_mapping_never_exposes_private_review_fields():
    row = {'model_key': 'black', 'ifc_global_id': 'id', 'mapping_status': 'CONFIRMED',
           'verification_status': 'PENDING_VERIFICATION', 'verified_snapshots': {'secret': 1},
           'detected_changes': ['secret'], 'verification_history': ['secret'], 'reason': 'secret'}
    result = api.public_mapping(row)
    assert 'verification_health' not in result
    assert not {'verified_snapshots', 'detected_changes', 'verification_history', 'reason', 'verification_status'} & result.keys()


def test_public_mapping_retains_relationship_status_without_review_health():
    row = {'mapping_status': 'CONFIRMED'}
    for status in (None, 'VERIFIED', 'PENDING_VERIFICATION', 'IFC_DELETED',
                   'ITEMIT_DELETED', 'BOTH_DELETED', 'UNABLE_TO_VERIFY', 'BASELINE_REQUIRED'):
        result = api.public_mapping({**row, 'verification_status': status})
        assert result['mapping_status'] == 'CONFIRMED'
        assert 'verification_health' not in result


def test_public_mapping_uses_minimal_verified_projection_without_history():
    row = {'mapping_status': 'CONFIRMED', 'ifc_name': 'Unverified current name', 'verified_snapshots': {'ifc': {'ifc_name': 'Verified name', 'ifc_description': None, 'internal_secret': 'hidden'}, 'itemit': {'name': 'Verified item', 'serial': 'OLD', 'collections': ['Visible', {'private': 'hidden'}], 'internal_secret': 'hidden'}}, 'detected_sources': {'ifc': {'ifc_name': 'Latest name'}}, 'verification_history': ['private']}
    response = api.public_mapping(row)
    assert response['ifc_name'] == 'Verified name' and response['itemit_name'] == 'Verified item'
    assert response['ifc_description'] is None and response['itemit_serial'] == 'OLD'
    assert response['itemit_collections'] == ['Visible']
    assert 'verified_snapshots' not in response and 'detected_sources' not in response and 'verification_history' not in response
    assert 'hidden' not in str(response) and 'Latest name' not in str(response)
    legacy = api.public_mapping({'mapping_status': 'CONFIRMED', 'ifc_name': 'Current unverified'})
    assert legacy['ifc_verified_available'] is False and legacy['ifc_name'] is None
