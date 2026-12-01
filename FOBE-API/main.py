"""HTTP access to synchronized FOBE assets and persistent IFC mappings."""

import json
import hashlib
import os
import sqlite3
import sys
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path
from room_resolution import room_compatibility, resolve_location, load_registry, RoomRegistryError
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from firestore_mapping_store import (
    FirestoreMappingStore,
    MappingAlreadyExists,
    MappingAssetAssigned,
    MappingConfirmed,
    MappingNotFound,
    MappingStoreUnavailable,
    StaleVerification,
    ResolutionNotEligible,
    mapping_lifecycle_id,
)
from mapping_change_detection import source_revision
from matching import filter_candidates, normalize_asset, normalize_ifc_element
from display_name import default_display_name, resolved_display_name
from ifc_index_store import IfcIndexError, IfcIndexStore, published_index_bundle, local_index_bundle
from mapped_assets_service import MappedAssetsService
from asset_reports import build_reports, csv_bytes
from excel_reports import workbook_bytes
from refresh_jobs import RefreshJobs, RefreshBusy
from unmapped_change_store import UnmappedChangeStore

DATABASE_PATH = Path(
    os.getenv(
        "FOBE_ASSET_DB",
        Path(__file__).resolve().parent.parent / "data" / "asset_sync.db",
    )
)
app = FastAPI(title="FOBE API", version="0.1.0")

@app.exception_handler(RoomRegistryError)
async def room_registry_error(request, exc):
    return JSONResponse(status_code=503, content={'detail': 'Room configuration is unavailable. Mapping cannot be confirmed.'})

@app.get('/rooms')
def get_rooms():
    return {'rooms': load_registry()}
MAPPING_STORE_FACTORY = FirestoreMappingStore
IFC_INDEX_STORE = IfcIndexStore()
UNMAPPED_CHANGE_STORE_FACTORY = UnmappedChangeStore


class MappingCreate(BaseModel):
    model_key: str = Field(min_length=1, max_length=120)
    ifc_global_id: str = Field(min_length=1, max_length=255)
    itemit_item_id: str = Field(min_length=1, max_length=255)
    mapping_status: Literal["CONFIRMED"] = "CONFIRMED"
    mapping_method: str = Field(default="MANUAL", min_length=1, max_length=40)
    notes: str | None = Field(default=None, max_length=4000)


class MappingUpdate(BaseModel):
    itemit_item_id: str | None = Field(default=None, min_length=1, max_length=255)
    mapping_method: str | None = Field(default=None, min_length=1, max_length=40)
    notes: str | None = Field(default=None, max_length=4000)


class DisplayNameUpdate(BaseModel):
    model_key: str = Field(min_length=1, max_length=120)
    ifc_global_id: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=1, max_length=300)


class VerificationRequest(BaseModel):
    model_key: str = Field(min_length=1, max_length=120)
    ifc_global_id: str = Field(min_length=1, max_length=255)
    source_revision: str = Field(min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')


class BaselineRequest(VerificationRequest):
    expected_version: int = Field(ge=0)
    expected_lifecycle: str = Field(min_length=1, max_length=100)


class ResolutionRequest(BaseModel):
    model_key: str = Field(min_length=1, max_length=120)
    ifc_global_id: str = Field(min_length=1, max_length=255)
    source_revision: str | None = Field(default=None, min_length=64, max_length=64, pattern=r'^[a-f0-9]{64}$')
    expected_version: int = Field(ge=0)
    expected_lifecycle: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=2000)
    operation_id: str = Field(min_length=8, max_length=100, pattern=r'^[a-zA-Z0-9_-]+$')


class RemapRequest(ResolutionRequest):
    replacement_model_key: str | None = Field(default=None, max_length=120)
    replacement_ifc_global_id: str | None = Field(default=None, max_length=255)
    replacement_itemit_item_id: str | None = Field(default=None, max_length=255)
    display_name_policy: Literal['retain', 'regenerate'] | None = None


class CandidateFilters(BaseModel):
    name: str | None = Field(default=None, max_length=500)
    serial: str | None = Field(default=None, max_length=500)
    location: str | None = Field(default=None, max_length=500)
    collection: str | None = Field(default=None, max_length=500)


class CandidateRequest(BaseModel):
    """Raw IFC metadata from BIM Studio; it is not a mapping request."""
    model_key: str | None = Field(default=None, max_length=120)
    global_id: str | None = Field(default=None, max_length=255)
    name: str | None = Field(default=None, max_length=1000)
    ifc_type: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    room: dict | str | None = None
    identifying_properties: dict | None = None
    classification: str | None = Field(default=None, max_length=80)
    filters: CandidateFilters = Field(default_factory=CandidateFilters)
    active_only: bool = True
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


@contextmanager
def database():
    if not DATABASE_PATH.is_file():
        raise HTTPException(status_code=503, detail="Asset database is unavailable")
    conn = sqlite3.connect(f"file:{DATABASE_PATH.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def require_itemit_item(itemit_item_id):
    # The existing synchronized inventory key is items.id, verified from schema.
    with database() as conn:
        exists = conn.execute("SELECT 1 FROM items WHERE id = ?", (itemit_item_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=422, detail="itemit_item_id does not exist in local inventory")


def itemit_asset_name(itemit_item_id):
    with database() as conn:
        row = conn.execute("SELECT name, raw_json FROM items WHERE id = ?", (itemit_item_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=422, detail="itemit_item_id does not exist in local inventory")
    return (json.loads(row["raw_json"]).get("name") or row["name"])


def canonical_ifc_identity(model_key, ifc_global_id):
    try:
        canonical = IFC_INDEX_STORE.resolve_mapping_identity(model_key, ifc_global_id)
    except IfcIndexError as error:
        raise HTTPException(status_code=503, detail=f"IFC index is unavailable: {error}") from error
    if not canonical:
        raise HTTPException(status_code=422, detail="IFC element does not exist in the configured IFC index")
    return canonical


def enrich_display_name(mapping):
    ifc_name = itemit_name = None
    try:
        index_row = IFC_INDEX_STORE.get(mapping["model_key"], mapping["ifc_global_id"])
        ifc_name = index_row.get("ifc_name") if index_row else None
    except IfcIndexError:
        pass
    try:
        itemit_name = itemit_asset_name(mapping["itemit_item_id"])
    except HTTPException:
        pass
    return {**mapping, "display_name": resolved_display_name(mapping, ifc_name, itemit_name)}


def public_mapping(mapping):
    """Expose relationship presentation only; verification snapshots are private."""
    allowed = {'mapping_id', 'document_id', 'model_key', 'ifc_global_id', 'itemit_item_id',
               'mapping_status', 'is_mapped', 'mapping_method', 'ifc_name', 'itemit_name',
               'display_name', 'display_name_source', 'created_at', 'updated_at'}
    public = {key: value for key, value in mapping.items() if key in allowed}
    # Publish only fields needed to render the last verified relationship, not
    # complete snapshots, detected changes or verification history.
    snapshots = mapping.get('verified_snapshots') or {}
    ifc = snapshots.get('ifc') if isinstance(snapshots, dict) else None
    itemit = snapshots.get('itemit') if isinstance(snapshots, dict) else None
    public['ifc_verified_available'] = isinstance(ifc, dict)
    public['itemit_verified_available'] = isinstance(itemit, dict)
    for field in ('ifc_name', 'ifc_type', 'ifc_description', 'ifc_object_type', 'ifc_tag'):
        value = ifc.get(field) if isinstance(ifc, dict) else None
        public[field] = value if isinstance(value, str) else None
    for field in ('name', 'serial', 'current_location', 'description', 'type'):
        value = itemit.get(field) if isinstance(itemit, dict) else None
        public['itemit_' + field] = value if isinstance(value, str) else None
    collections = itemit.get('collections') if isinstance(itemit, dict) else None
    public['itemit_collections'] = [value for value in collections if isinstance(value, str)] if isinstance(collections, list) else None
    return public


def mapping_store():
    return MAPPING_STORE_FACTORY()


def unmapped_change_store():
    configured = os.getenv('FOBE_UNMAPPED_CHANGE_DB', '').strip()
    path = Path(configured) if configured else PROJECT_ROOT / 'data' / 'unmapped_change_monitor.db'
    if not path.is_absolute(): path = PROJECT_ROOT / path
    return UNMAPPED_CHANGE_STORE_FACTORY(path, DATABASE_PATH)


def active_mapping_membership(rows=None):
    rows = mapping_store().list() if rows is None else rows
    return ({(row['model_key'], row['ifc_global_id']) for row in rows},
            {row['itemit_item_id'] for row in rows})


def require_mapping_writes_enabled():
    """Fail closed: unauthenticated writes must be opted into for local use."""
    if os.getenv("FOBE_ENABLE_MAPPING_WRITES", "false").lower() not in {"1", "true", "yes"}:
        raise HTTPException(
            status_code=403,
            detail="Mapping writes are disabled. Set FOBE_ENABLE_MAPPING_WRITES=true only for trusted local development.",
        )


def mapping_actor() -> str:
    # There is no request authentication yet. Do not imply this is an identity
    # asserted by a user; deployment must add auth before exposing writes.
    return os.getenv("FOBE_MAPPING_ACTOR", "local-unverified")


def require_verification_access(token: str | None):
    require_mapping_writes_enabled()


def require_resolution_access(token):
    require_verification_access(token)
    if os.getenv('FOBE_MANUAL_RESOLUTION_ENABLED', 'false').lower() not in {'1', 'true', 'yes'}:
        raise HTTPException(status_code=403, detail='Manual mapping resolution is disabled')


@app.middleware('http')
async def protect_legacy_mapping_writes(request, call_next):
    """Apply the service gate to legacy writes as well as verification writes."""
    path, method = request.url.path, request.method
    if method == 'DELETE' and path.startswith('/mappings/'):
        return JSONResponse(status_code=403, content={'detail': 'Unlinking is disabled until archival is implemented'})
    protected = (method == 'POST' and path in {'/mappings', '/mappings/display-name'}) or (method in {'PUT', 'DELETE'} and path.startswith('/mappings/'))
    if protected:
        try:
            require_verification_access(request.headers.get('X-Verification-Token'))
        except HTTPException as error:
            return JSONResponse(status_code=error.status_code, content={'detail': error.detail})
    return await call_next(request)


def load_verification_bundle():
    url = os.getenv('FOBE_PUBLISHED_IFC_INDEX_URL', '').strip()
    directory = os.getenv('FOBE_PUBLISHED_IFC_INDEX_DIR', '').strip()
    if not url and not directory:
        return None
    try:
        if directory:
            path = Path(directory)
            return local_index_bundle(path if path.is_absolute() else PROJECT_ROOT / path)
        return published_index_bundle(url)
    except IfcIndexError:
        return {'models': {}, 'revision': None, 'retrieved_at': None}


def source_snapshots(model_key, ifc_global_id, itemit_item_id, bundle=None):
    """Read trusted local sources; a missing SQLite row is not deletion evidence."""
    latest = {'ifc': None, 'itemit': None}
    available = {'ifc': False, 'itemit': False}
    try:
        rows = bundle['models'].get(model_key) if bundle is not None else IFC_INDEX_STORE.fresh_model_records(model_key)
        if rows is None:
            raise IfcIndexError('Model unavailable')
        latest['ifc'] = next((row for row in rows if row['ifc_global_id'] == ifc_global_id), None)
        # Legacy local manifests do not authenticate their index contents.
        # Presence is useful, but absence is not sufficient deletion evidence.
        available['ifc'] = bundle is not None or latest['ifc'] is not None
    except (IfcIndexError, OSError, AttributeError):
        pass
    try:
        with database() as conn:
            conn.execute('BEGIN')
            successful = conn.execute("SELECT completed_at FROM sync_runs WHERE status = 'SUCCESS' ORDER BY completed_at DESC LIMIT 1").fetchone()
            row = conn.execute(ASSET_SELECT + ' WHERE i.id = ?', (itemit_item_id,)).fetchone()
            if successful and row:
                asset = serialize_asset(row)
                if asset['is_active']:
                    asset['collection_memberships'] = sorted(asset['collection_memberships'], key=lambda value: (value.get('id') or '', value.get('name') or ''))
                    asset['collections'] = sorted(asset['collections'])
                    latest['itemit'] = asset
                    available['itemit'] = True
                else:
                    event = conn.execute("SELECT event_type FROM change_events WHERE item_id = ? AND event_type IN ('ITEM_REMOVED','ITEM_RESTORED','ITEM_ADDED') ORDER BY id DESC LIMIT 1", (itemit_item_id,)).fetchone()
                    available['itemit'] = bool(event and event['event_type'] == 'ITEM_REMOVED')
    except (HTTPException, sqlite3.Error, ValueError, TypeError, KeyError):
        pass
    return latest, available


def last_successful_sync():
    try:
        with database() as conn:
            row = conn.execute("SELECT completed_at FROM sync_runs WHERE status = 'SUCCESS' ORDER BY completed_at DESC LIMIT 1").fetchone()
            return row['completed_at'] if row else None
    except (HTTPException, sqlite3.Error):
        return None


def refresh_check(sync_ok, set_stage):
    observed_at = datetime.now(timezone.utc).isoformat()
    bundle = load_verification_bundle()
    warnings = []
    if not bundle or not bundle.get('revision'):
        warnings.append('Published IFC index bundle is unavailable or not configured.')
    set_stage('CHECKING_MAPPINGS')
    store = mapping_store()
    checked = []
    mapping_rows = store.list()
    for row in mapping_rows:
        latest, available = source_snapshots(row['model_key'], row['ifc_global_id'], row['itemit_item_id'], bundle)
        if not sync_ok:
            latest['itemit'] = None
            available['itemit'] = False
        if not bundle or not bundle.get('revision'):
            latest['ifc'] = None
            available['ifc'] = False
        checked.append(store.check_verification(row['model_key'], row['ifc_global_id'], latest, available, row.get('verification_version', 0), bundle))
    set_stage('CHECKING_UNMAPPED')
    mapped_ifc, mapped_items = active_mapping_membership(mapping_rows)
    informational_ifc = informational_itemit = 0
    monitor = unmapped_change_store()
    try:
        if hasattr(store, 'list_history'):
            monitor.reconcile_archives(store.list_history())
        informational_ifc = monitor.process_ifc(bundle, mapped_ifc, observed_at=observed_at)
        if sync_ok:
            informational_itemit = monitor.process_itemit_events(mapped_items)
        else:
            warnings.append('itemit synchronization did not complete successfully; unmapped itemit changes were not processed.')
        if hasattr(store, 'list_history'):
            monitor.reconcile_archives(store.list_history())
            mapped_ifc, mapped_items = active_mapping_membership(store.list())
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        warnings.append(f'Unmapped change monitoring was unavailable: {error}')
    statuses = [row.get('verification_status', 'BASELINE_REQUIRED') for row in checked]
    if 'UNABLE_TO_VERIFY' in statuses:
        warnings.append('Some mapping sources could not be verified.')
    return {'checked': len(checked), 'requiring_review': sum(row.get('verification_status', 'BASELINE_REQUIRED') not in {'VERIFIED', 'BASELINE_REQUIRED', 'UNABLE_TO_VERIFY'} for row in checked) + len(monitor.current(mapped_ifc, mapped_items)),
            'modified': statuses.count('PENDING_VERIFICATION'), 'deleted': sum(value in {'IFC_DELETED', 'ITEMIT_DELETED', 'BOTH_DELETED'} for value in statuses),
            'baseline_required': statuses.count('BASELINE_REQUIRED'), 'unavailable': statuses.count('UNABLE_TO_VERIFY'),
            'unmapped_ifc_modified': informational_ifc, 'unmapped_itemit_modified': informational_itemit,
            'ifc_revision': bundle.get('revision') if bundle else None,
            'ifc_retrieved_at': bundle.get('retrieved_at') if bundle else None, 'warnings': warnings}


def completed_sync_run(started_at):
    """Check the success record for the specific lock owner, without migrating SQLite."""
    try:
        with database() as conn:
            row = conn.execute(
                "SELECT completed_at FROM sync_runs WHERE started_at = ? AND status = 'SUCCESS' AND process_completed_at IS NOT NULL",
                (started_at,),
            ).fetchone()
            return row['completed_at'] if row else None
    except (HTTPException, sqlite3.Error):
        return None


REFRESH_JOBS = RefreshJobs(PROJECT_ROOT, refresh_check, last_successful_sync, completed_run=completed_sync_run)


def require_refresh_access(token):
    if os.getenv('FOBE_MANUAL_REFRESH_ENABLED', 'false').lower() not in {'1', 'true', 'yes'}:
        raise HTTPException(status_code=403, detail='Manual refresh is disabled')
    require_verification_access(token)


@app.get('/sync/refresh-capability')
def refresh_capability(x_verification_token: str | None = Header(default=None)):
    try:
        require_refresh_access(x_verification_token)
        return {'available': True}
    except HTTPException:
        return {'available': False}


@app.post('/sync/refresh', status_code=status.HTTP_202_ACCEPTED)
def start_refresh(x_verification_token: str | None = Header(default=None)):
    require_refresh_access(x_verification_token)
    if DATABASE_PATH.resolve() != (PROJECT_ROOT / 'data' / 'asset_sync.db').resolve():
        raise HTTPException(status_code=409, detail='API database differs from the synchronizer database; manual refresh is unavailable')
    try:
        return REFRESH_JOBS.start()
    except RefreshBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get('/sync/refresh/{job_id}')
def get_refresh_status(job_id: str, x_verification_token: str | None = Header(default=None)):
    require_refresh_access(x_verification_token)
    job = REFRESH_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail='Refresh job not found')
    return job


def mapping_error(error):
    if isinstance(error, MappingAssetAssigned):
        raise HTTPException(
            status_code=409,
            detail="itemit_item_id is already mapped to another IFC element",
        ) from error
    if isinstance(error, MappingConfirmed):
        raise HTTPException(
            status_code=409,
            detail="This IFC element is already mapped and confirmed.",
        ) from error
    if isinstance(error, MappingNotFound):
        raise HTTPException(status_code=404, detail="IFC mapping not found") from error
    if isinstance(error, MappingAlreadyExists):
        raise HTTPException(status_code=409, detail="A mapping already exists for this model_key and ifc_global_id") from error
    if isinstance(error, MappingStoreUnavailable):
        raise HTTPException(status_code=503, detail=str(error)) from error
    raise error


def serialize_asset(row):
    asset = json.loads(row["raw_json"])
    asset["is_active"] = bool(row["is_active"])
    asset["current_location"] = row["location"]
    asset["collection_memberships"] = json.loads(row["collection_memberships_json"] or "[]")
    # Kept for the existing BIM Studio collection filter.
    asset["collections"] = [membership["name"] for membership in asset["collection_memberships"]]
    return asset


def serialize_collection(row):
    """Expose a collection even when it has no item memberships."""
    collection = json.loads(row["raw_json"] or "{}")
    collection["id"] = row["id"]
    collection["name"] = row["name"]
    collection["parent_id"] = row["parent_id"]
    collection["is_active"] = bool(row["is_active"])
    return collection


ASSET_SELECT = """
    SELECT i.raw_json, i.is_active, l.location,
           COALESCE((
             SELECT json_group_array(json_object('id', c.id, 'name', c.name, 'source', ic.source))
               FROM item_collections ic
               JOIN collections c ON c.id = ic.collection_id
              WHERE ic.item_id = i.id
           ), '[]') AS collection_memberships_json
      FROM items i
 LEFT JOIN item_locations l ON l.item_id = i.id
"""


def inventory_assets(active_only=True, limit=None, offset=0):
    with database() as conn:
        query, params = ASSET_SELECT, []
        if active_only:
            query += " WHERE i.is_active = 1"
        query += " ORDER BY i.name, i.id"
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        return [serialize_asset(row) for row in conn.execute(query, params)]


def mapped_assets_service():
    return MappedAssetsService(mapping_store(), IFC_INDEX_STORE, inventory_assets)


def mapped_assets_error(error):
    if isinstance(error, MappingStoreUnavailable):
        mapping_error(error)
    if isinstance(error, IfcIndexError):
        raise HTTPException(status_code=503, detail=f"IFC index is unavailable: {error}") from error
    raise error


@app.get("/health")
def health():
    with database() as conn:
        try:
            latest = conn.execute(
                "SELECT completed_at FROM sync_runs WHERE status = 'SUCCESS' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError:
            # Databases created before run logging are still readable.
            latest = None
    return {"status": "ok", "last_successful_sync": latest["completed_at"] if latest else None}


@app.get("/assets")
def list_assets(active_only: bool = True, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return inventory_assets(active_only=active_only, limit=limit, offset=offset)


@app.get("/assets/{asset_id}")
def get_asset(asset_id: str):
    with database() as conn:
        row = conn.execute(ASSET_SELECT + " WHERE i.id = ?", (asset_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Asset not found")
    return serialize_asset(row)


@app.get("/mapped-assets")
def list_mapped_assets():
    """Read-only unified confirmed mappings; protect this endpoint before public deployment."""
    try:
        return mapped_assets_service().records()
    except (MappingStoreUnavailable, IfcIndexError) as error:
        mapped_assets_error(error)


@app.get("/mapped-assets.csv", response_class=PlainTextResponse)
def export_mapped_assets_csv(report: Literal['complete', 'confirmed', 'changes'] | None = None, format: Literal['csv', 'xlsx'] = 'csv'):
    """Read-only CSV export of /mapped-assets; protect before public deployment."""
    try:
        if report:
            # Reports contain review details; retain the existing review access gate.
            require_verification_access(None)
            index_directory = Path(os.getenv('FOBE_PUBLISHED_IFC_INDEX_DIR') or str(IFC_INDEX_STORE.directory))
            if not index_directory.is_absolute(): index_directory = PROJECT_ROOT / index_directory
            bundle = local_index_bundle(index_directory)
            records = [row for group in bundle['models'].values() for row in group]
            store = mapping_store()
            mappings = store.list()
            archives = store.list_history()
            monitor = unmapped_change_store()
            # Open the monitoring database read-only: its normal connector also performs migrations.
            if not monitor.path.is_file():
                raise HTTPException(status_code=503, detail='Change monitoring data is unavailable')
            with sqlite3.connect(f'file:{monitor.path.resolve().as_posix()}?mode=ro', uri=True) as conn:
                conn.row_factory = sqlite3.Row
                monitor_rows = conn.execute('''SELECT h.*, c.model_key AS current_model_key, c.source_name AS current_source_name, c.updated_at AS current_updated_at FROM informational_current c JOIN informational_history h ON h.id=c.history_id''').fetchall()
            cutoffs = {}
            for archive in archives:
                previous = archive.get('original_mapping') or {}
                resolved = archive.get('resolved_at')
                if not resolved or not previous.get('model_key') or not previous.get('ifc_global_id') or not previous.get('itemit_item_id'): continue
                for identity in (('ifc', previous['model_key'], previous['ifc_global_id']), ('itemit', None, previous['itemit_item_id'])):
                    cutoffs[identity] = max(cutoffs.get(identity, ''), str(resolved))
            unmapped = []
            for row in monitor_rows:
                identity = row['source_identity']
                if row['source_category'] == 'ifc': identity = json.loads(identity)[1]
                identity_key = (row['source_category'], row['current_model_key'] if row['source_category'] == 'ifc' else None, identity)
                if row['current_updated_at'] <= cutoffs.get(identity_key, ''): continue
                unmapped.append({'source_category': row['source_category'], 'source_identity': identity, 'model_key': row['current_model_key'], 'source_name': row['current_source_name'], 'changed_fields': json.loads(row['changed_fields_json']), 'detected_at': row['detected_at']})
            assets = inventory_assets(active_only=False, limit=None)
            reports = build_reports(mappings, records, assets, unmapped)
            columns, rows = reports[report]
            prefix = {'complete': 'Complete_Asset_Register', 'confirmed': 'Confirmed_Mappings', 'changes': 'Asset_Change_Report'}[report]
            from datetime import timedelta
            day = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
            if format == 'xlsx':
                try: ifc_published = json.loads((index_directory / 'manifest.json').read_text(encoding='utf-8')).get('generatedAt')
                except (OSError, ValueError): ifc_published = None
                try: itemit_synced = health().get('last_successful_sync')
                except (HTTPException, sqlite3.Error): itemit_synced = None
                content = workbook_bytes(report, reports, ifc_sync=ifc_published, itemit_sync=itemit_synced, active_item_ids={asset['id'] for asset in assets if asset.get('is_active')})
                return Response(content, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', headers={'Content-Disposition': f'attachment; filename="{prefix}_{day}.xlsx"'})
            return Response(csv_bytes(columns, rows), media_type='text/csv', headers={'Content-Disposition': f'attachment; filename="{prefix}_{day}.csv"'})
        if format != 'csv':
            raise HTTPException(status_code=422, detail='Select a report for Excel export')
        return PlainTextResponse(
            mapped_assets_service().csv(), media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=mapped-assets.csv"},
        )
    except (MappingStoreUnavailable, IfcIndexError) as error:
        mapped_assets_error(error)
    except (sqlite3.Error, OSError, ValueError) as error:
        raise HTTPException(status_code=503, detail='Report source data is unavailable or inconsistent') from error


@app.get("/collections")
def list_collections(
    active_only: bool = True,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """List synchronized collections, including collections without assets."""
    with database() as conn:
        query = "SELECT id, name, parent_id, raw_json, is_active FROM collections"
        params = []
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY name, id LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = conn.execute(query, params).fetchall()
    return [serialize_collection(row) for row in rows]


@app.get("/collections/{collection_id}")
def get_collection(collection_id: str):
    with database() as conn:
        row = conn.execute(
            "SELECT id, name, parent_id, raw_json, is_active FROM collections WHERE id = ?",
            (collection_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Collection not found")
    return serialize_collection(row)


@app.post("/matching/candidates")
def retrieve_candidates(payload: CandidateRequest):
    """Return a paged, read-only inventory pool for a selected IFC element.

    Metadata is normalized only for transparent filtering and future analysis.
    No name, type, collection, or room match creates or changes a mapping.
    """
    assets = inventory_assets(active_only=payload.active_only, limit=None)
    prepared = [{**asset, "normalized": normalize_asset(asset)} for asset in assets]
    filtered = filter_candidates(prepared, payload.filters.model_dump())
    page = filtered[payload.offset:payload.offset + payload.limit]
    return {
        "ifc": {"raw": payload.model_dump(exclude={"filters", "limit", "offset", "active_only"}), "normalized": normalize_ifc_element(payload.model_dump())},
        "filters_applied": payload.filters.model_dump(),
        "total": len(filtered),
        "offset": payload.offset,
        "limit": payload.limit,
        "candidates": page,
        "notice": "Candidates are retrieval results only; no physical identity or mapping is inferred.",
    }


def require_same_room(model_key, itemit):
    if not isinstance(itemit, dict):
        raise HTTPException(status_code=422, detail='The itemit source is unavailable; room cannot be confirmed.')
    rooms = load_registry()
    expected = next((room for room in rooms if room['modelKey'] == model_key), None)
    if not expected:
        raise HTTPException(status_code=422, detail='The IFC room is not registered.')
    result = resolve_location(itemit.get('current_location'), rooms)
    errors = {'missing': 'The itemit asset has no location.', 'unrecognized': 'The itemit location does not identify a registered room.', 'ambiguous': 'The itemit location has conflicting room information.'}
    if result['status'] != 'resolved':
        raise HTTPException(status_code=422, detail=errors[result['status']])
    if result['modelKey'] != model_key:
        actual = next(room for room in rooms if room['modelKey'] == result['modelKey'])
        raise HTTPException(status_code=422, detail=f"This asset belongs to {actual['locationAliases'][0]} ({actual['roomCode']}). Only assets from {expected['locationAliases'][0]} ({expected['roomCode']}) can be mapped to this element.")


@app.post("/mappings", status_code=status.HTTP_201_CREATED)
def create_mapping(payload: MappingCreate):
    require_mapping_writes_enabled()
    require_itemit_item(payload.itemit_item_id)
    model_key, ifc_global_id = canonical_ifc_identity(payload.model_key, payload.ifc_global_id)
    try:
        ifc = IFC_INDEX_STORE.get(model_key, ifc_global_id)
        itemit_name = itemit_asset_name(payload.itemit_item_id)
        bundle = load_verification_bundle()
        if not bundle or not bundle.get('revision'):
            raise HTTPException(status_code=503, detail='Cannot confirm mapping: validated IFC indexes are unavailable. Refresh data and try again.')
        latest, available = source_snapshots(model_key, ifc_global_id, payload.itemit_item_id, bundle)
        if not all(available.get(key) and isinstance(latest.get(key), dict) for key in ('ifc', 'itemit')):
            raise HTTPException(status_code=503, detail='Cannot confirm mapping: both IFC and itemit snapshots must be available and present. Refresh data and try again.')
        require_same_room(model_key, latest['itemit'])
        created = mapping_store().create({
            **payload.model_dump(exclude={"mapping_status", "model_key", "ifc_global_id"}),
            "model_key": model_key,
            "ifc_global_id": ifc_global_id,
            "mapping_status": "CONFIRMED",
            "ifc_name": ifc.get("ifc_name") if ifc else None,
            "itemit_name": itemit_name,
            "display_name": default_display_name(ifc.get("ifc_name") if ifc else None, itemit_name),
            "display_name_source": "AUTO",
            "authenticated_user": mapping_actor(),
            "verified_snapshots": latest,
            "verification_status": "VERIFIED",
            "last_verified_at": datetime.now(timezone.utc).isoformat(),
            "verification_history": [],
        })
        # A fresh lifecycle always starts from fresh verified snapshots; older
        # informational records remain in local history but cannot reappear
        # after this relationship is later unmapped.
        try:
            unmapped_change_store().suppress_current(model_key=model_key, ifc_global_id=ifc_global_id, itemit_item_id=payload.itemit_item_id)
        except (sqlite3.Error, OSError):
            # The Firestore transaction has already committed. Never report a
            # failed confirmation for a relationship that actually exists.
            import logging
            logging.exception('Unable to suppress prior informational changes')
        return created
    except (MappingAlreadyExists, MappingAssetAssigned, MappingConfirmed, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.get("/mappings")
def list_mappings(model_key: str | None = None, itemit_item_id: str | None = None):
    try:
        return [public_mapping(enrich_display_name(row)) for row in mapping_store().list(model_key=model_key, itemit_item_id=itemit_item_id)]
    except MappingStoreUnavailable as error:
        mapping_error(error)


@app.get("/mappings/status")
def get_mapping_status(model_key: str, ifc_global_id: str):
    try:
        return public_mapping(enrich_display_name(mapping_store().get(model_key, ifc_global_id)))
    except (MappingNotFound, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.post('/mappings/check-changes')
def check_mapping_changes(x_verification_token: str | None = Header(default=None)):
    require_verification_access(x_verification_token)
    store = mapping_store()
    try:
        rows = store.list()
        bundle = load_verification_bundle()
        checked = []
        for row in rows:
            latest, available = source_snapshots(row['model_key'], row['ifc_global_id'], row['itemit_item_id'], bundle)
            checked.append(store.check_verification(row['model_key'], row['ifc_global_id'], latest, available, row.get('verification_version', 0), bundle))
        affected = [row for row in checked if row.get('verification_status') != 'VERIFIED']
        return {'checked': len(checked), 'affected': len(affected), 'mappings': affected}
    except StaleVerification as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (MappingNotFound, MappingConfirmed, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.get('/mappings/pending-verification')
def pending_mapping_verification(x_verification_token: str | None = Header(default=None)):
    require_verification_access(x_verification_token)
    try:
        rows = mapping_store().list()
        try:
            with database() as conn:
                locations = {item['id']: item['location'] for item in conn.execute('SELECT i.id, l.location FROM items i LEFT JOIN item_locations l ON l.item_id=i.id WHERE i.is_active=1')}
        except (sqlite3.Error, OSError, HTTPException):
            locations = None
        result = []
        for row in rows:
            enriched = {**row, 'mapping_lifecycle_id': mapping_lifecycle_id(row)}
            if locations is None:
                enriched['room_issue'] = 'unknown'
            elif row.get('itemit_item_id') in locations:
                location = locations[row['itemit_item_id']]
                room_state = room_compatibility(row.get('model_key'), location)
                if room_state != 'same':
                    enriched.update(room_issue=room_state, room_current_location=location)
            else:
                enriched['room_issue'] = 'unknown'
            if row.get('verification_status', 'BASELINE_REQUIRED') != 'VERIFIED' or enriched.get('room_issue'):
                result.append(enriched)
        return result
    except MappingStoreUnavailable as error:
        mapping_error(error)


@app.get('/changes/unmapped')
def current_unmapped_changes(x_verification_token: str | None = Header(default=None)):
    """Read-only current informational feed; no source refresh occurs here."""
    require_verification_access(x_verification_token)
    try:
        store = mapping_store()
        monitor = unmapped_change_store()
        monitor.reconcile_archives(store.list_history())
        mapped_ifc, mapped_items = active_mapping_membership(store.list())
        return monitor.current(mapped_ifc, mapped_items)
    except MappingStoreUnavailable as error:
        mapping_error(error)
    except (sqlite3.Error, OSError) as error:
        raise HTTPException(status_code=503, detail='Unmapped change monitor is unavailable') from error


@app.get('/changes/unmapped/history')
def unmapped_change_history(limit: int = Query(500, ge=1, le=1000), x_verification_token: str | None = Header(default=None)):
    """Read-only local monitoring history.  It exposes no mapping history."""
    require_verification_access(x_verification_token)
    try:
        return unmapped_change_store().history(limit=limit)
    except (sqlite3.Error, OSError) as error:
        raise HTTPException(status_code=503, detail='Unmapped change monitor is unavailable') from error


@app.get('/mappings/verification-capability')
def verification_capability(x_verification_token: str | None = Header(default=None)):
    try:
        require_verification_access(x_verification_token)
        return {'can_read': True, 'can_verify': True}
    except HTTPException:
        return {'can_read': False, 'can_verify': False}


@app.get('/mappings/management')
def mapping_management(model_key: str, ifc_global_id: str, x_verification_token: str | None = Header(default=None)):
    require_verification_access(x_verification_token)
    try:
        row = mapping_store().get(model_key, ifc_global_id)
        bundle = load_verification_bundle()
        latest, available = source_snapshots(model_key, ifc_global_id, row['itemit_item_id'], bundle)
        if not bundle or not bundle.get('revision'):
            latest['ifc'] = None
            available['ifc'] = False
        return {'model_key': model_key, 'ifc_global_id': ifc_global_id, 'itemit_item_id': row['itemit_item_id'],
                'verification_status': row.get('verification_status', 'BASELINE_REQUIRED'),
                'baseline_required': not all(isinstance((row.get('verified_snapshots') or {}).get(key), dict) for key in ('ifc', 'itemit')),
                'current_sources': latest, 'available': available,
                'current_revision': source_revision({'latest': latest, 'available': available}),
                'source_revision': row.get('source_revision'), 'verification_version': row.get('verification_version', 0),
                'mapping_lifecycle_id': mapping_lifecycle_id(row)}
    except (MappingNotFound, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.post('/mappings/establish-baseline')
def establish_baseline(payload: BaselineRequest, x_verification_token: str | None = Header(default=None)):
    require_verification_access(x_verification_token)
    store = mapping_store()
    try:
        row = store.get(payload.model_key, payload.ifc_global_id)
        bundle = load_verification_bundle()
        if not bundle or not bundle.get('revision'):
            raise HTTPException(status_code=503, detail='Validated IFC indexes are unavailable')
        latest, available = source_snapshots(payload.model_key, payload.ifc_global_id, row['itemit_item_id'], bundle)
        if not all(available.get(key) and isinstance(latest.get(key), dict) for key in ('ifc', 'itemit')):
            raise HTTPException(status_code=503, detail='Both current sources must be available to establish a baseline')
        require_same_room(payload.model_key, latest['itemit'])
        current = source_revision({'latest': latest, 'available': available})
        return store.verify_sources(payload.model_key, payload.ifc_global_id, payload.source_revision, current, mapping_actor(), initial_sources=latest, expected_version=payload.expected_version, expected_lifecycle=payload.expected_lifecycle)
    except StaleVerification as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (MappingNotFound, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.get('/mappings/resolution-capability')
def resolution_capability(x_verification_token: str | None = Header(default=None)):
    try:
        require_resolution_access(x_verification_token)
        return {'can_read_history': True, 'can_unlink': True, 'can_remap': True}
    except HTTPException:
        return {'can_read_history': False, 'can_unlink': False, 'can_remap': False}


@app.get('/mappings/history')
def mapping_history(x_verification_token: str | None = Header(default=None)):
    require_resolution_access(x_verification_token)
    try: return mapping_store().list_history()
    except MappingStoreUnavailable as error: mapping_error(error)


def _resolution(payload, action):
    if not payload.reason.strip(): raise HTTPException(status_code=400, detail='Resolution reason must not be blank')
    fingerprint = hashlib.sha256(json.dumps({'action': action, **payload.model_dump()}, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
    store = mapping_store()
    try:
        prior = store.get_resolution(payload.operation_id, fingerprint)
        if prior: return prior
        row = store.get(payload.model_key, payload.ifc_global_id)
        bundle = None
        latest = None
        current_status = row.get('verification_status')
        expected_presence = {'ITEMIT_DELETED': (True, False), 'IFC_DELETED': (False, True), 'BOTH_DELETED': (False, False)}
        if action == 'REMAP':
            bundle = load_verification_bundle()
            latest, available = source_snapshots(payload.model_key, payload.ifc_global_id, row['itemit_item_id'], bundle)
            if not all(available.values()): raise HTTPException(status_code=503, detail='Source information is unavailable; retry the check')
            current_revision = source_revision({'latest': latest, 'available': available})
            if current_revision != payload.source_revision: raise StaleVerification('Source data changed; review again')
            if current_status not in expected_presence or (isinstance(latest['ifc'], dict), isinstance(latest['itemit'], dict)) != expected_presence[current_status]:
                raise ResolutionNotEligible('Source deletion must be confirmed again before resolution')
        replacement = None
        if action == 'REMAP':
            if current_status == 'ITEMIT_DELETED':
                if not payload.replacement_itemit_item_id or payload.replacement_model_key or payload.replacement_ifc_global_id:
                    raise HTTPException(status_code=422, detail='Select one replacement itemit asset')
                new_model, new_guid, new_item = payload.model_key, payload.ifc_global_id, payload.replacement_itemit_item_id
            elif current_status == 'IFC_DELETED':
                if not payload.replacement_model_key or not payload.replacement_ifc_global_id or payload.replacement_itemit_item_id or payload.replacement_model_key == 'building':
                    raise HTTPException(status_code=422, detail='Select one room-model IFC element')
                new_model, new_guid, new_item = payload.replacement_model_key, payload.replacement_ifc_global_id, row['itemit_item_id']
            else:
                raise ResolutionNotEligible('Both deleted sources require unlinking')
            new_latest, new_available = source_snapshots(new_model, new_guid, new_item, bundle)
            if not all(new_available.values()): raise HTTPException(status_code=503, detail='Replacement sources could not be verified')
            if not all(isinstance(new_latest[key], dict) for key in ('ifc', 'itemit')):
                raise HTTPException(status_code=422, detail='Replacement source does not exist or is inactive')
            require_same_room(new_model, new_latest['itemit'])
            ifc_type = str(new_latest['ifc'].get('ifc_type') or '').strip().upper()
            excluded = {'IFCPROJECT', 'IFCSITE', 'IFCBUILDING', 'IFCBUILDINGSTOREY', 'IFCSPACE', 'IFCGROUP', 'IFCGRID', 'IFCMATERIAL', 'IFCSURFACESTYLE', 'IFCOPENINGELEMENT', 'IFCDISTRIBUTIONPORT'}
            if current_status == 'IFC_DELETED' and (not ifc_type or ifc_type.endswith('TYPE') or ifc_type in excluded):
                raise HTTPException(status_code=422, detail='Replacement IFC element is not eligible')
            custom = row.get('display_name_source') == 'CUSTOM'
            if custom and not payload.display_name_policy: raise HTTPException(status_code=422, detail='Choose whether to retain or regenerate the custom display name')
            retain = custom and payload.display_name_policy == 'retain'
            replacement = {'model_key': new_model, 'ifc_global_id': new_guid, 'itemit_item_id': new_item,
                           'ifc_name': new_latest['ifc'].get('ifc_name'), 'itemit_name': new_latest['itemit'].get('name'),
                           'display_name': row.get('display_name') if retain else default_display_name(new_latest['ifc'].get('ifc_name'), new_latest['itemit'].get('name')),
                           'display_name_source': 'CUSTOM' if retain else 'AUTO', 'mapping_method': 'MANUAL', 'verified_snapshots': new_latest}
        return store.resolve_mapping(model_key=payload.model_key, ifc_global_id=payload.ifc_global_id, revision=payload.source_revision,
                                     expected_version=payload.expected_version, expected_lifecycle=payload.expected_lifecycle, reason=payload.reason, operation_id=payload.operation_id,
                                     fingerprint=fingerprint, replacement=replacement)
    except HTTPException: raise
    except StaleVerification as error:
        try:
            prior = store.get_resolution(payload.operation_id, fingerprint)
            if prior: return prior
        except StaleVerification: pass
        except MappingStoreUnavailable as unavailable: mapping_error(unavailable)
        raise HTTPException(status_code=409, detail=str(error) or 'Mapping or source is no longer current') from error
    except (ResolutionNotEligible, MappingAlreadyExists, MappingAssetAssigned) as error:
        raise HTTPException(status_code=409, detail=str(error) or 'Mapping or replacement is no longer available') from error
    except MappingNotFound as error:
        try:
            prior = store.get_resolution(payload.operation_id, fingerprint)
            if prior: return prior
        except StaleVerification as conflict:
            raise HTTPException(status_code=409, detail=str(conflict)) from conflict
        except MappingStoreUnavailable as unavailable:
            mapping_error(unavailable)
        mapping_error(error)
    except MappingStoreUnavailable as error: mapping_error(error)


@app.post('/mappings/unlink')
def unlink_mapping(payload: ResolutionRequest, x_verification_token: str | None = Header(default=None)):
    require_resolution_access(x_verification_token)
    return _resolution(payload, 'UNLINK')


@app.post('/mappings/remap')
def remap_mapping(payload: RemapRequest, x_verification_token: str | None = Header(default=None)):
    require_resolution_access(x_verification_token)
    return _resolution(payload, 'REMAP')


@app.post('/mappings/verify')
def verify_mapping(payload: VerificationRequest, x_verification_token: str | None = Header(default=None)):
    require_verification_access(x_verification_token)
    store = mapping_store()
    try:
        row = store.get(payload.model_key, payload.ifc_global_id)
        latest, available = source_snapshots(payload.model_key, payload.ifc_global_id, row['itemit_item_id'], load_verification_bundle())
        if not all(available.values()):
            raise HTTPException(status_code=503, detail='Both sources must be available for verification')
        require_same_room(payload.model_key, latest.get('itemit'))
        current_revision = source_revision({'latest': latest, 'available': available})
        return store.verify_sources(payload.model_key, payload.ifc_global_id, payload.source_revision, current_revision, mapping_actor())
    except StaleVerification as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (MappingNotFound, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.post("/mappings/display-name")
def update_mapping_display_name(payload: DisplayNameUpdate):
    require_mapping_writes_enabled()
    display_name = payload.display_name
    if not display_name.strip():
        raise HTTPException(status_code=400, detail="display_name must not be blank")
    try:
        return public_mapping(enrich_display_name(mapping_store().update_display_name(
            payload.model_key, payload.ifc_global_id, display_name
        )))
    except (MappingNotFound, MappingAlreadyExists, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.put("/mappings/{model_key}/{ifc_global_id}")
def update_mapping(model_key: str, ifc_global_id: str, payload: MappingUpdate):
    require_mapping_writes_enabled()
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="At least one mapping field is required")
    if "itemit_item_id" in changes:
        require_itemit_item(changes["itemit_item_id"])
    changes["authenticated_user"] = mapping_actor()
    try:
        return mapping_store().update(model_key, ifc_global_id, changes)
    except (MappingNotFound, MappingConfirmed, MappingStoreUnavailable) as error:
        mapping_error(error)


@app.delete("/mappings/{model_key}/{ifc_global_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_mapping(model_key: str, ifc_global_id: str):
    require_mapping_writes_enabled()
    try:
        mapping_store().delete(model_key, ifc_global_id)
    except (MappingNotFound, MappingStoreUnavailable) as error:
        mapping_error(error)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
