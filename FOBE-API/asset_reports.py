"""Read-only reports: verified values for mappings and current values for unmapped assets."""
import csv
import io
import json
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta

from firestore_mapping_store import is_active_mapping, mapping_document_id
from display_name import resolved_display_name
root = str(Path(__file__).resolve().parents[1])
if root not in sys.path: sys.path.insert(0, root)
from storage.change_properties import meaningful_mapped_changes

REGISTER_COLUMNS = ['No.', 'Record Type', 'Mapping Display Name', 'Mapping Status', 'Review Status', 'Room', 'IFC Element Name', 'IFC Element Type', 'IFC Model', 'IFC Description', 'IFC Tag', 'itemit Asset Name', 'itemit Serial Number', 'itemit Location', 'itemit Description', 'itemit Collection', 'itemit Asset Type', 'Mapping Method', 'Mapping Created At (UTC+8)', 'Last Verified At (UTC+8)', 'Last Checked At (UTC+8)', 'Detected Changes', 'IFC Source Availability', 'itemit Source Availability', 'IFC GlobalId', 'itemit UUID', 'Mapping ID']
CHANGE_COLUMNS = ['No.', 'Asset Name', 'Mapping Display Name', 'Mapping Status', 'Review Status', 'Room', 'Change Type', 'Source', 'Changed Property', 'Previous Value', 'Latest Value', 'Detected At (UTC+8)', 'Last Verified At (UTC+8)', 'IFC GlobalId', 'itemit UUID', 'Mapping ID']
ROOMS = {'black': 'Black Room', 'white': 'White Room', 'foyer': 'Foyer', 'research': 'Research Room', 'building': 'Building Overview'}
STATUS = {'VERIFIED': 'Verified', 'PENDING_VERIFICATION': 'Pending verification', 'BASELINE_REQUIRED': 'Initial verification required', 'UNABLE_TO_VERIFY': 'Source unavailable', 'IFC_DELETED': 'Source deleted', 'ITEMIT_DELETED': 'Source deleted', 'BOTH_DELETED': 'Source deleted'}
EXCLUDED_TYPES = {'IFCPROJECT', 'IFCSITE', 'IFCBUILDING', 'IFCBUILDINGSTOREY', 'IFCSPACE', 'IFCGROUP', 'IFCGRID', 'IFCMATERIAL', 'IFCSURFACESTYLE', 'IFCOPENINGELEMENT', 'IFCDISTRIBUTIONPORT'}

def timestamp(value):
    if not value: return ''
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError): return ''

def safe(value):
    if value is None: return ''
    if isinstance(value, (dict, list)): value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    value = str(value)
    if value.lstrip(' \t\r\n').startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')): value = "'" + value
    return value

def property_name(value):
    return {'serial': 'Serial number', 'name': 'Asset name', 'ifc_name': 'Element name', 'ifc_type': 'IFC type', 'ifc_description': 'Description', 'ifc_object_type': 'Object type', 'ifc_tag': 'Tag', 'ifc_classification': 'Classification', 'description': 'Description', 'type': 'Asset type', 'current_location': 'Location', 'collections': 'Collections', 'archived': 'Archived status'}.get(value, str(value or '').replace('_', ' ').capitalize())

def review(mapping):
    if mapping.get('unavailable_sources'): return 'Source unavailable'
    return STATUS.get(mapping.get('review_status') or mapping.get('verification_status'), 'Initial verification required')

def csv_bytes(columns, rows):
    output = io.StringIO(newline=''); writer = csv.writer(output, lineterminator='\r\n'); writer.writerow(columns)
    for number, row in enumerate(rows, 1): writer.writerow([number, *(safe(row.get(key)) for key in columns[1:])])
    return ('\ufeff' + output.getvalue()).encode('utf-8')

def build_reports(mappings, ifc_records, assets, unmapped):
    mappings = [{**m, 'detected_changes': meaningful_mapped_changes(m.get('detected_changes'))} for m in mappings if is_active_mapping(m)]
    ifc = {(x['model_key'], x['ifc_global_id']): x for x in ifc_records}; items = {x['id']: x for x in assets}
    mapped_ifc = {(m['model_key'], m['ifc_global_id']) for m in mappings}; mapped_items = {m['itemit_item_id'] for m in mappings}
    if len(mapped_ifc) != len(mappings) or len(mapped_items) != len(mappings): raise ValueError('Duplicate active mapping identities')
    monitored_ifc = {(x.get('model_key'), x.get('source_identity')) for x in unmapped if x.get('source_category') == 'ifc'}
    monitored_items = {x.get('source_identity') for x in unmapped if x.get('source_category') == 'itemit'}
    register, confirmed, changes = [], [], []
    def record(mapping=None, element=None, asset=None):
        mapping, element, asset = mapping or {}, element or {}, asset or {}
        model = mapping.get('model_key') or element.get('model_key'); guid = mapping.get('ifc_global_id') or element.get('ifc_global_id'); item_id = mapping.get('itemit_item_id') or asset.get('id')
        active = bool(mapping)
        current_element, current_asset = element, asset
        if active:
            snapshots = mapping.get('verified_snapshots') or {}
            element = snapshots.get('ifc') if isinstance(snapshots.get('ifc'), dict) else {}
            asset = snapshots.get('itemit') if isinstance(snapshots.get('itemit'), dict) else {}
        name = resolved_display_name(mapping, element.get('ifc_name'), asset.get('name')) if active else ''
        status = review(mapping) if active else ('Informational change' if (model, guid) in monitored_ifc or item_id in monitored_items else 'Not applicable')
        if active and status != 'Source deleted' and (not current_element or not current_asset): status = 'Source unavailable'
        return {'Record Type': 'Confirmed mapping' if active else ('Unmapped IFC element' if guid else 'Unmapped itemit asset'), 'Mapping Display Name': name, 'Mapping Status': 'Confirmed' if active else 'Not mapped', 'Review Status': status, 'Room': ROOMS.get(model, model or ''), 'IFC Element Name': element.get('ifc_name'), 'IFC Element Type': element.get('ifc_type'), 'IFC Model': ROOMS.get(model, model or ''), 'IFC Description': element.get('ifc_description'), 'IFC Tag': element.get('ifc_tag'), 'itemit Asset Name': asset.get('name'), 'itemit Serial Number': asset.get('serial'), 'itemit Location': asset.get('current_location'), 'itemit Description': asset.get('description'), 'itemit Collection': ', '.join(asset.get('collections') or []), 'itemit Asset Type': asset.get('type'), 'Mapping Method': mapping.get('mapping_method'), 'Mapping Created At (UTC+8)': timestamp(mapping.get('created_at')), 'Last Verified At (UTC+8)': timestamp(mapping.get('last_verified_at')), 'Last Checked At (UTC+8)': timestamp(mapping.get('last_checked_at')), 'Detected Changes': ', '.join(property_name(c.get('field')) for c in mapping.get('detected_changes', []) if c.get('type') == 'MODIFIED'), 'IFC Source Availability': ('Unavailable' if 'ifc' in mapping.get('unavailable_sources', []) else ('Available' if current_element else ('Missing' if active else ''))), 'itemit Source Availability': ('Unavailable' if 'itemit' in mapping.get('unavailable_sources', []) else ('Available' if current_asset else ('Missing' if active else ''))), 'IFC GlobalId': guid, 'itemit UUID': item_id, 'Mapping ID': mapping.get('mapping_id') or (mapping_document_id(model, guid) if active else '')}
    for mapping in mappings:
        row = record(mapping, ifc.get((mapping['model_key'], mapping['ifc_global_id'])), items.get(mapping['itemit_item_id'])); confirmed.append(row); register.append(row)
        for change in mapping.get('detected_changes', []):
            if change.get('type') != 'MODIFIED': continue
            changes.append({'Asset Name': row['itemit Asset Name'] or row['IFC Element Name'], 'Mapping Display Name': row['Mapping Display Name'], 'Mapping Status': 'Confirmed', 'Review Status': row['Review Status'], 'Room': row['Room'], 'Change Type': 'Modified property', 'Source': 'IFC' if change.get('source') == 'ifc' else 'itemit', 'Changed Property': property_name(change.get('field')), 'Previous Value': change.get('previous'), 'Latest Value': change.get('latest'), 'Detected At (UTC+8)': timestamp(mapping.get('detected_at')), 'Last Verified At (UTC+8)': row['Last Verified At (UTC+8)'], 'IFC GlobalId': row['IFC GlobalId'], 'itemit UUID': row['itemit UUID'], 'Mapping ID': row['Mapping ID']})
        for change in mapping.get('detected_changes', []):
            if change.get('type') not in ('DELETED', 'RESTORED'): continue
            changes.append({'Asset Name': row['itemit Asset Name'] or row['IFC Element Name'], 'Mapping Display Name': row['Mapping Display Name'], 'Mapping Status': 'Confirmed', 'Review Status': row['Review Status'], 'Room': row['Room'], 'Change Type': 'Source deleted' if change['type'] == 'DELETED' else 'Source restored', 'Source': 'IFC' if change.get('source') == 'ifc' else 'itemit', 'Detected At (UTC+8)': timestamp(mapping.get('detected_at')), 'Last Verified At (UTC+8)': row['Last Verified At (UTC+8)'], 'IFC GlobalId': row['IFC GlobalId'], 'itemit UUID': row['itemit UUID'], 'Mapping ID': row['Mapping ID']})
        for source in mapping.get('unavailable_sources', []):
            changes.append({'Asset Name': row['itemit Asset Name'] or row['IFC Element Name'], 'Mapping Display Name': row['Mapping Display Name'], 'Mapping Status': 'Confirmed', 'Review Status': 'Source unavailable', 'Room': row['Room'], 'Change Type': 'Source unavailable', 'Source': 'IFC' if source == 'ifc' else 'itemit', 'Detected At (UTC+8)': timestamp(mapping.get('detected_at')), 'Last Verified At (UTC+8)': row['Last Verified At (UTC+8)'], 'IFC GlobalId': row['IFC GlobalId'], 'itemit UUID': row['itemit UUID'], 'Mapping ID': row['Mapping ID']})
    by_guid = {}
    for model, guid in ifc:
        if model != 'building': by_guid.setdefault(guid, []).append(model)
    for identity, element in ifc.items():
        model, guid = identity
        if identity in mapped_ifc or (model == 'building' and len(by_guid.get(guid, [])) == 1): continue
        ifc_type = str(element.get('ifc_type') or '').upper().strip()
        if ifc_type.endswith('TYPE') or ifc_type in EXCLUDED_TYPES: continue
        register.append(record(element=element))
    for item_id, asset in items.items():
        if item_id not in mapped_items and asset.get('is_active'): register.append(record(asset=asset))
    monitor_lookup = {(x.get('source_category'), x.get('model_key') if x.get('source_category') == 'ifc' else None, x.get('source_identity')): x for x in unmapped}
    for row in register:
        if row['Record Type'] == 'Confirmed mapping': continue
        model = next((key for key, value in ROOMS.items() if value == row['IFC Model']), row['IFC Model'])
        identity = ('ifc', model, row['IFC GlobalId']) if row['IFC GlobalId'] else ('itemit', None, row['itemit UUID'])
        row['Detected Changes'] = ', '.join(property_name(field) for field in (monitor_lookup.get(identity, {}).get('changed_fields') or {}))
    for change in unmapped:
        source = change.get('source_category'); identity = change.get('source_identity'); model = change.get('model_key')
        if (source == 'ifc' and (model, identity) in mapped_ifc) or (source == 'itemit' and identity in mapped_items): continue
        for field, values in (change.get('changed_fields') or {}).items():
            changes.append({'Asset Name': change.get('source_name'), 'Mapping Status': 'Not mapped', 'Review Status': 'Informational change', 'Room': ROOMS.get(model, model or ''), 'Change Type': 'Modified property', 'Source': 'IFC' if source == 'ifc' else 'itemit', 'Changed Property': property_name(field), 'Previous Value': values.get('previous'), 'Latest Value': values.get('latest'), 'Detected At (UTC+8)': timestamp(change.get('detected_at')), 'IFC GlobalId': identity if source == 'ifc' else '', 'itemit UUID': identity if source == 'itemit' else ''})
    return {'complete': (REGISTER_COLUMNS, register), 'confirmed': (REGISTER_COLUMNS, confirmed), 'changes': (CHANGE_COLUMNS, changes)}
