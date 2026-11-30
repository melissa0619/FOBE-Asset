# Technical guide

## Architecture and ownership

The browser communicates through Node-RED and FastAPI; the Pages deployment reaches Node-RED through Cloudflare. The synchronizer (`main.py`, `api/`, `handlers/`, `storage/`) reads itemit and stores its latest inventory and synchronization history in SQLite. FastAPI uses the SQLite inventory, generated IFC indexes and Firestore. No IFC index or complete itemit inventory is duplicated into Firestore.

`frontend/` contains Vite source and tests. `public/` contains source indexes, fragments, WASM and worker; the root Pages HTML, `assets/`, `fragments/`, `ifc-index/`, `wasm/` and `worker.mjs` are deployment copies. `scripts/build-frontend.mjs` rebuilds those root copies. `config/backend.json` is the public runtime endpoint, and `scripts/watch-tunnel.cjs` can publish tunnel changes.

SQLite tables include `items`, `collections`, `item_locations`, `item_collections`, `change_events`, `sync_runs` and `sync_metadata`. The separately configurable monitoring database stores IFC inventory baselines, successful itemit event cursor, current informational changes, append-only informational history and lifecycle reconciliation boundaries. Failed synchronization or incomplete IFC bundles must not be interpreted as deletion.

## Firestore and identity

The existing collections are `ifc_item_mappings`, `ifc_item_mapping_assignments` and `ifc_item_mapping_history`. Deterministic mapping IDs use `(model_key, IFC GlobalId)`; itemit uses its stable asset UUID. Model keys are `building`, `black`, `white`, `foyer`, `research`. Local IFC IDs are not persistent identities. A Building Overview selection resolves to a room model only for a unique GlobalId match; ambiguity must not select an arbitrary room.

The v2 schema groups mapping presentation under `mapping`, IFC and itemit identities and verified snapshots under `ifc` and `itemit`, verification data under `verification`, timestamps under `metadata`, and preserves other fields in `legacy_fields`. The adapter reads legacy and v2 records. `FOBE_SCHEMA_V2_WRITES` defaults off. Reservations protect mapping uniqueness; transactional archives retain snapshots, reason, operation and lifecycle metadata. Old writers that bypass reservations must not run concurrently.

## Mapping and change lifecycle

Mapping and verification status are independent. Confirmation requires current IFC and itemit snapshots; changes do not automatically alter confirmed relationships. Legacy mappings without snapshots require explicit baseline establishment in Mapping Review. Checks compare the last verified snapshots against the latest trusted sources, preserve previous/latest values and track unavailable, removed and restored sources separately. Verification uses the existing transaction and validates source revision and lifecycle/version; unmapping requires a reason and archives the relationship transactionally while releasing reservations. Hard DELETE is blocked. Informational changes to unmapped assets do not require verification; additions and deletions are not reported as informational modifications.

Confirmed mapping views and confirmed report rows display the last verified IFC and itemit presentation fields; Change Review compares that baseline with latest source values. Unmapped inventory uses latest source values. For a mapping without a verified baseline, those verified fields are unavailable until an authorized user establishes one. The existing public mapping responses expose a limited projection of verified names, types, description, tag, serial, location and collections so the public views can display them. They do not expose complete snapshots, detected changes or verification history. These verified values are historical source information and their public exposure must be reviewed for the deployment environment.

Refresh reuses the synchronization lock. If a scheduled run is active, the manual job waits for it and requires its matching successful completion marker. It then validates published IFC indexes and checks mappings; an incomplete source remains unavailable. Firestore and SQLite do not share a distributed transaction: reconciliation and version checks reduce, but cannot eliminate, cross-system race windows.

## API and exports

FastAPI paths are forwarded under `/api` by Node-RED:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health`, `/assets`, `/assets/{id}`, `/collections`, `/collections/{id}` | Health and synchronized inventory |
| POST | `/matching/candidates` | Candidate search; does not create mappings |
| GET | `/mappings`, `/mappings/status` | Active mappings and a selected identity |
| POST | `/mappings` | Confirm a mapping with verified snapshots |
| POST | `/mappings/display-name` | Edit presentation name only |
| GET/POST | `/sync/refresh-capability`, `/sync/refresh`, `/sync/refresh/{job_id}` | Capability, request and job polling |
| POST | `/mappings/check-changes`, `/mappings/verify`, `/mappings/establish-baseline` | Detection and explicit verification |
| GET | `/mappings/pending-verification`, `/mappings/verification-capability`, `/mappings/management` | Review and baseline context |
| GET | `/changes/unmapped`, `/changes/unmapped/history`, `/mappings/history`, `/mappings/resolution-capability` | Informational changes, histories and capabilities |
| POST | `/mappings/unlink`, `/mappings/remap` | Explicit transactional resolution |
| GET | `/mapped-assets`, `/mapped-assets.csv` | Existing projection and CSV export |

`/mapped-assets.csv?report=complete|confirmed|changes&format=csv|xlsx` uses a shared read-only projection. No report request synchronizes data. The complete workbook has Summary, Asset Register, Confirmed Mappings, Unmapped IFC, Unmapped itemit and Detected Changes. Dates use Malaysia time; identifiers are text, and formula-like content is kept literal. CSV uses UTF-8 BOM; Excel may still coerce CSV identifiers unless imported as text. Excel bytes must remain binary through Node-RED. Report access follows the mapping-review write flag, which is not authentication.

## Tests and maintenance

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
npm test
npm run test:browser
node .\node_modules\vite\bin\vite.js build --config vite.config.js --outDir "$env:TEMP\fobe-validation-build"
Push-Location .\FOBE-API
..\.venv\Scripts\python.exe -m pytest tests -q
Pop-Location
```

Firestore emulator tests require a cached emulator JAR, Java and explicit opt-in. From `FOBE-API`, set `FOBE_RUN_FIRESTORE_EMULATOR=1` and run `..\.venv\Scripts\python.exe -m pytest tests/test_firestore_emulator.py -q`; they use an isolated demo project. The lifecycle browser test is opt-in and uses isolated dependencies; consult its test setup before running it. Never point tests at a production project. The historical UI comparison requires `FOBE_UI_REFERENCE_DIR`.

`FOBE-API/mapping_integrity_audit.py` is a read-only diagnostic, not a migration. Monitor Firestore archive growth and document-size limits. The legacy maintenance gateway was retired; the SQLite-to-Firestore migration utility remains for historical recovery review and is not required by the normal application. Verification review remains in Asset Mapping. Review exposure and authorization before enabling public maintenance features.
