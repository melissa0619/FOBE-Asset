# FOBE Asset Management

FOBE-Assets is an FYP application connecting BIM/IFC elements to itemit assets. Staff can explore a building model, create confirmed mappings, review source changes and download a complete Excel asset report.

The system combines a Vite/Three.js IFC viewer, Python itemit synchronization to SQLite, FastAPI, Firestore, Node-RED, Cloudflare and GitHub Pages. Mapping identities use a model key and IFC GlobalId plus the itemit asset UUID.

`data/asset_sync.db` holds the synchronized itemit inventory and synchronization history; `data/unmapped_change_monitor.db` holds unmapped-change baselines and informational history; Firestore holds confirmed mappings, verified snapshots, reservations and archives. Raw IFC files are publishing inputs, generated IFC JSON indexes provide metadata, and fragment files provide the 3D geometry.

Change Review compares selected IFC and ItemIT properties. Mapped changes remain pending until explicitly verified; unmapped modifications are informational and accumulate by property. See the technical guide for the monitored fields and limitations.

## Quick start (Windows)

Install Node.js, Python 3.11 or compatible, Git and Node-RED. From the repository root:

```powershell
npm ci
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt -r .\FOBE-API\requirements.txt
Copy-Item .\.env.example .\.env
```

Configure credentials and a synchronized local database as described in the setup guide. Start FastAPI and Node-RED, then run `npm run dev` and open `http://localhost:5173/AssetManagement/`. The API defaults to `127.0.0.1:8000`; Vite proxies `/api` to Node-RED at `127.0.0.1:1880`.

- [Setup and deployment](docs/SETUP_AND_DEPLOYMENT.md)
- [Technical guide](docs/TECHNICAL_GUIDE.md)
- [User guide](docs/USER_GUIDE.md)

**Security:** write, refresh and resolution flags are off by default. The API does not authenticate individual users; flags are not access control. Do not expose maintenance routes publicly without explicit approval and an appropriate security boundary. Never commit `.env`, credentials, live databases or logs.


The physical room registry is maintained in `config/rooms.json` and provided by FastAPI at `GET /rooms`. New mappings require an exact room-code and alias match.
