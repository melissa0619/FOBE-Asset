"""Read-only mapping/reservation audit; never creates or modifies Firestore data."""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict

from firestore_mapping_store import COLLECTION_NAME, ASSIGNMENT_COLLECTION, global_assignment_document_id, mapping_document_id, is_active_mapping, mapping_lifecycle_id
from mapping_schema import to_legacy


def audit_records(mappings, reservations):
    """Audit (document_id, data) pairs without changing either collection."""
    owners, identities, items = {}, defaultdict(list), defaultdict(list)
    findings = {'missing_reservations': [], 'conflicting_reservations': [], 'duplicate_ifc': [],
                'duplicate_asset_assignments': [], 'missing_lifecycle': [], 'missing_snapshots': [],
                'invalid_references': [], 'orphan_reservations': []}
    active = 0
    reservation_map = dict(reservations)
    for doc_id, row in mappings:
        if not is_active_mapping(row): continue
        row = to_legacy(row)
        active += 1
        model, guid, asset = row.get('model_key'), row.get('ifc_global_id'), row.get('itemit_item_id')
        if not all(isinstance(value, str) and value.strip() for value in (model, guid, asset)):
            findings['invalid_references'].append(doc_id); continue
        if doc_id != mapping_document_id(model, guid): findings['invalid_references'].append(doc_id)
        identities[(model, guid)].append(doc_id); items[asset].append(doc_id)
        expected = global_assignment_document_id(asset); owners[expected] = doc_id
        reserved = reservation_map.get(expected)
        if reserved is None: findings['missing_reservations'].append(doc_id)
        elif (reserved.get('mapping_id') != doc_id or reserved.get('model_key') != model or reserved.get('itemit_item_id') != asset
              or (reserved.get('lifecycle_id') and reserved['lifecycle_id'] != mapping_lifecycle_id(row))):
            findings['conflicting_reservations'].append(doc_id)
        if not mapping_lifecycle_id(row): findings['missing_lifecycle'].append(doc_id)
        snapshots = row.get('verified_snapshots')
        if not isinstance(snapshots, dict) or not all(isinstance(snapshots.get(key), dict) for key in ('ifc', 'itemit')): findings['missing_snapshots'].append(doc_id)
    findings['duplicate_ifc'] = [ids for ids in identities.values() if len(ids) > 1]
    findings['duplicate_asset_assignments'] = [ids for ids in items.values() if len(ids) > 1]
    for reservation_id, row in reservations:
        if reservation_id not in owners: findings['orphan_reservations'].append(reservation_id)
    flagged = set(findings['missing_reservations'] + findings['conflicting_reservations'] + findings['missing_lifecycle'] + findings['missing_snapshots'] + findings['invalid_references'])
    for groups in (findings['duplicate_ifc'], findings['duplicate_asset_assignments']):
        for ids in groups: flagged.update(ids)
    return {'total_active_mappings': active, 'legacy_mappings': len(set(findings['missing_lifecycle']) | set(findings['missing_snapshots']) | set(findings['missing_reservations'])),
            'records_requiring_investigation': len(flagged), 'findings': findings}


def main():
    parser = argparse.ArgumentParser(description='Read-only Firestore mapping audit. Does not migrate or write.')
    parser.add_argument('--project', required=True)
    parser.add_argument('--allow-live-read', action='store_true', help='Explicitly permit a read-only audit without emulator')
    args = parser.parse_args()
    emulator = os.getenv('FIRESTORE_EMULATOR_HOST')
    if emulator:
        if not (emulator.startswith('127.0.0.1:') or emulator.startswith('localhost:')) or not args.project.startswith('demo-'):
            parser.error('Emulator audits require a loopback emulator and demo- project')
        from google.auth.credentials import AnonymousCredentials
        credentials = AnonymousCredentials()
    elif args.allow_live_read:
        credentials = None
    else:
        parser.error('Set a loopback FIRESTORE_EMULATOR_HOST or explicitly use --allow-live-read')
    from google.cloud import firestore
    client = firestore.Client(project=args.project, credentials=credentials)
    mappings = [(doc.id, doc.to_dict() or {}) for doc in client.collection(COLLECTION_NAME).stream()]
    reservations = [(doc.id, doc.to_dict() or {}) for doc in client.collection(ASSIGNMENT_COLLECTION).stream()]
    print(json.dumps(audit_records(mappings, reservations), indent=2))


if __name__ == '__main__': main()
