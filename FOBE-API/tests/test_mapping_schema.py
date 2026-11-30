from datetime import datetime, timezone
import pytest

from mapping_schema import MappingSchemaError, to_legacy, to_v2


def test_legacy_conversion_preserves_snapshots_timestamps_and_unknown_fields():
    value = {'model_key': 'black', 'ifc_global_id': 'guid', 'itemit_item_id': 'asset',
             'mapping_status': 'CONFIRMED', 'mapping_lifecycle_id': 'life',
             'created_at': datetime.now(timezone.utc), 'review_status': 'PENDING_VERIFICATION',
             'verification_status': 'UNABLE_TO_VERIFY', 'verified_snapshots': {'ifc': {'name': 'old'}, 'itemit': {'serial': 's'}},
             'unknown_value': {'retain': True}}
    nested = to_v2(value)
    assert nested['verification']['review_status'] != nested['verification']['status']
    assert nested['metadata']['created_at'] == value['created_at']
    assert to_legacy(nested) == value
    assert to_v2(nested) == nested


def test_legacy_missing_baseline_remains_missing():
    value = {'model_key': 'black', 'ifc_global_id': 'guid', 'itemit_item_id': 'asset'}
    assert 'verified_snapshots' not in to_legacy(to_v2(value))


@pytest.mark.parametrize('snapshots', [None, {}])
def test_explicit_empty_baseline_is_preserved(snapshots):
    value = {'verified_snapshots': snapshots}
    assert to_legacy(to_v2(value)) == value


def test_refuses_reserved_field_collision():
    with pytest.raises(MappingSchemaError):
        to_v2({'verified_snapshots_extra': {'unexpected': True}})
