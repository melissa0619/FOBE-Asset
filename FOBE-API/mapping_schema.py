"""Lossless conversion between legacy mapping records and schema v2.

This module does not write Firestore and preserves native Firestore values.
The mapping store uses this adapter for legacy and v2 reads and transactions.
"""
from copy import deepcopy


class MappingSchemaError(ValueError):
    """The input cannot be converted without losing information."""

FIELDS = {
    'mapping_status': ('mapping', 'status'),
    'mapping_method': ('mapping', 'method'),
    'display_name': ('mapping', 'display_name'),
    'display_name_source': ('mapping', 'display_name_source'),
    'model_key': ('ifc', 'model_key'),
    'ifc_global_id': ('ifc', 'global_id'),
    'itemit_item_id': ('itemit', 'asset_id'),
    'verification_status': ('verification', 'status'),
    'verification_version': ('verification', 'version'),
    'last_verified_at': ('verification', 'verified_at'),
    'source_revision': ('verification', 'source_revision'),
    'review_status': ('verification', 'review_status'),
    'created_at': ('metadata', 'created_at'),
    'updated_at': ('metadata', 'updated_at'),
}


def to_v2(record):
    if not isinstance(record, dict):
        raise MappingSchemaError('Mapping must be an object')
    if record.get('schema_version') == 2:
        return deepcopy(record)
    remaining = deepcopy(record)
    if 'verified_snapshots_extra' in remaining:
        raise MappingSchemaError('Reserved adapter field already exists')
    output = {'schema_version': 2, 'lifecycle_id': remaining.pop('mapping_lifecycle_id', None),
              'mapping': {}, 'ifc': {}, 'itemit': {}, 'verification': {}, 'metadata': {}}
    for flat, (group, name) in FIELDS.items():
        if flat in remaining:
            output[group][name] = remaining.pop(flat)
    snapshots_present = 'verified_snapshots' in remaining
    snapshots = remaining.pop('verified_snapshots', None)
    if snapshots_present and not snapshots:
        remaining['verified_snapshots'] = snapshots
    elif snapshots is not None:
        if not isinstance(snapshots, dict):
            raise MappingSchemaError('Verified snapshots must be an object or null')
        for source in ('ifc', 'itemit'):
            if source in snapshots:
                output[source]['verified_snapshot'] = snapshots[source]
        extra = {key: value for key, value in snapshots.items() if key not in ('ifc', 'itemit')}
        if extra:
            remaining['verified_snapshots_extra'] = extra
    # Preserve unknown fields until they are explicitly audited; no values are
    # silently dropped during a proposed migration.
    if remaining:
        output['legacy_fields'] = remaining
    return output


def to_legacy(record):
    if not isinstance(record, dict):
        raise MappingSchemaError('Mapping must be an object')
    if record.get('schema_version') != 2:
        return deepcopy(record)
    output = deepcopy(record.get('legacy_fields') or {})
    if not isinstance(output, dict):
        raise MappingSchemaError('Legacy fields must be an object')
    if record.get('lifecycle_id') is not None:
        output['mapping_lifecycle_id'] = deepcopy(record['lifecycle_id'])
    for flat, (group, name) in FIELDS.items():
        if name in (record.get(group) or {}):
            output[flat] = deepcopy(record[group][name])
    snapshots = output.pop('verified_snapshots_extra', {})
    if not isinstance(snapshots, dict):
        raise MappingSchemaError('Extra verified snapshots must be an object')
    for source in ('ifc', 'itemit'):
        if 'verified_snapshot' in (record.get(source) or {}):
            snapshots[source] = deepcopy(record[source]['verified_snapshot'])
    if snapshots:
        output['verified_snapshots'] = snapshots
    return output
