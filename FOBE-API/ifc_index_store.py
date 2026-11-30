"""Validated, read-only access to generated IFC element indexes."""

from __future__ import annotations

import json
import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


INDEX_SCHEMA_VERSION = "1.0"
_INDEX_FILE = re.compile(r"^[A-Za-z0-9_-]+\.index\.json$")
_DEFAULT_DIRECTORY = Path(__file__).resolve().parent.parent / "public" / "ifc-index"


class IfcIndexError(RuntimeError):
    """Raised when the generated IFC index bundle is unavailable or invalid."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise IfcIndexError('Published IFC index redirects are not accepted')


def published_index_bundle(base_url: str) -> dict[str, Any]:
    """Fetch one immutable, hash-validated manifest and its indexes into memory."""
    parsed = urlsplit(base_url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise IfcIndexError('Published IFC index URL must be a configured HTTPS directory')
    base = base_url.rstrip('/') + '/'
    opener = build_opener(_NoRedirect())
    def fetch(name, limit):
        try:
            with opener.open(Request(urljoin(base, name), headers={'Accept': 'application/json'}), timeout=15) as response:
                data = response.read(limit + 1)
            if len(data) > limit:
                raise IfcIndexError('Published IFC index exceeds size limit')
            return data
        except IfcIndexError:
            raise
        except Exception as error:
            raise IfcIndexError(f'Published IFC index retrieval failed: {name}') from error
    return _validated_index_bundle(fetch, required_models={'building', 'black', 'white', 'foyer', 'research'})


def local_index_bundle(directory: str | Path) -> dict[str, Any]:
    """Read an integrity-checked local published bundle without writing to it."""
    root = Path(directory).resolve()
    def fetch(name, limit):
        try:
            path = (root / name).resolve()
            if path.parent != root:
                raise IfcIndexError('IFC index path escapes the configured directory')
            with path.open('rb') as source:
                data = source.read(limit + 1)
            if len(data) > limit:
                raise IfcIndexError('Local IFC index exceeds size limit')
            return data
        except IfcIndexError:
            raise
        except OSError as error:
            raise IfcIndexError(f'Local IFC index unavailable: {name}') from error
    result = _validated_index_bundle(fetch, required_models={'building', 'black', 'white', 'foyer', 'research'})
    return result


def _validated_index_bundle(fetch, required_models=None) -> dict[str, Any]:
    """Validate both local and HTTPS bundles using identical integrity checks."""
    def parse(raw):
        try:
            result = json.loads(raw)
            if not isinstance(result, dict): raise ValueError('not an object')
            return result
        except (ValueError, UnicodeDecodeError) as error:
            raise IfcIndexError('Invalid published IFC index JSON') from error
    manifest_bytes = fetch('manifest.json', 1024 * 1024)
    manifest = parse(manifest_bytes)
    if manifest.get('schemaVersion') != INDEX_SCHEMA_VERSION or not isinstance(manifest.get('models'), list) or not manifest.get('generatedAt'):
        raise IfcIndexError('Invalid published IFC manifest')
    records, seen = {}, set()
    for model in manifest['models']:
        if not isinstance(model, dict): raise IfcIndexError('Invalid published IFC model')
        key, filename, digest = model.get('key'), model.get('file'), model.get('indexSha256')
        if not isinstance(key, str) or not key or key in records or not isinstance(filename, str) or not _INDEX_FILE.fullmatch(filename) or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise IfcIndexError('Published IFC manifest requires unique models and index SHA-256')
        raw = fetch(filename, 50 * 1024 * 1024)
        if hashlib.sha256(raw).hexdigest() != digest: raise IfcIndexError('Published IFC index hash mismatch')
        index = parse(raw)
        elements = index.get('elements')
        if index.get('schemaVersion') != INDEX_SCHEMA_VERSION or index.get('modelKey') != key or index.get('sourceSha256') != model.get('sourceSha256') or not re.fullmatch(r'[a-f0-9]{64}', str(model.get('sourceSha256', ''))) or not isinstance(elements, list) or len(elements) != model.get('elementCount') or index.get('elementCount') != len(elements):
            raise IfcIndexError('Published IFC index identity or revision mismatch')
        if required_models is not None and (not elements or not isinstance(model.get('elementCount'), int)):
            raise IfcIndexError('Local IFC model index is empty or incomplete')
        rows = []
        for element in elements:
            identity = element.get('identity') if isinstance(element, dict) else None
            if not isinstance(identity, dict) or identity.get('modelKey') != key or not isinstance(identity.get('globalId'), str) or not identity['globalId'] or (key, identity['globalId']) in seen:
                raise IfcIndexError('Published IFC index contains invalid or duplicate identity')
            if required_models is not None and not re.fullmatch(r'[0-3][0-9A-Za-z_$]{21}', identity['globalId']):
                raise IfcIndexError('Local IFC index contains an invalid GlobalId')
            seen.add((key, identity['globalId']))
            rows.append(IfcIndexStore._normalise(element))
        records[key] = rows
    if not records: raise IfcIndexError('Published IFC manifest contains no models')
    if required_models is not None and set(records) != required_models:
        raise IfcIndexError('Local IFC manifest must contain all five configured models')
    if fetch('manifest.json', 1024 * 1024) != manifest_bytes:
        raise IfcIndexError('IFC manifest changed during retrieval')
    return {'models': records, 'revision': hashlib.sha256(manifest_bytes).hexdigest(), 'retrieved_at': datetime.now(timezone.utc).isoformat()}


class IfcIndexStore:
    """Load and cache trusted IFC indexes; never writes index data or mappings."""

    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory or os.getenv("FOBE_IFC_INDEX_DIR", _DEFAULT_DIRECTORY)).resolve()
        self._records: list[dict[str, Any]] | None = None
        self._by_identity: dict[tuple[str, str], dict[str, Any]] | None = None

    @staticmethod
    def _normalise(element: dict[str, Any]) -> dict[str, Any]:
        identity = element["identity"]
        candidate = element.get("candidate") or {}
        return {
            "model_key": identity["modelKey"],
            "ifc_global_id": identity["globalId"],
            "ifc_stable_key": identity.get("stableKey") or f'{identity["modelKey"]}:{identity["globalId"]}',
            "ifc_name": element.get("name"),
            "ifc_type": element.get("ifcType"),
            "ifc_description": element.get("description"),
            "ifc_object_type": element.get("objectType"),
            "ifc_tag": element.get("tag"),
            "ifc_classification": candidate.get("classification"),
        }

    def _read_json(self, path: Path) -> dict[str, Any]:
        try:
            with path.open(encoding="utf-8") as source:
                value = json.load(source)
        except (OSError, json.JSONDecodeError) as error:
            raise IfcIndexError(f"Unable to read IFC index file: {path.name}") from error
        if not isinstance(value, dict):
            raise IfcIndexError(f"IFC index file is not an object: {path.name}")
        return value

    def _load(self) -> None:
        if self._records is not None:
            return
        manifest_path = self.directory / "manifest.json"
        manifest = self._read_json(manifest_path)
        models = manifest.get("models")
        if manifest.get("schemaVersion") != INDEX_SCHEMA_VERSION or not isinstance(models, list):
            raise IfcIndexError("IFC index manifest has an unsupported schema")

        records: list[dict[str, Any]] = []
        identities: set[tuple[str, str]] = set()
        model_keys: set[str] = set()
        for model in models:
            if not isinstance(model, dict) or not isinstance(model.get("key"), str):
                raise IfcIndexError("IFC index manifest contains an invalid model")
            key, filename = model["key"], model.get("file")
            if key in model_keys or not isinstance(filename, str) or not _INDEX_FILE.fullmatch(filename):
                raise IfcIndexError("IFC index manifest contains duplicate models or invalid file references")
            model_keys.add(key)
            index_path = (self.directory / filename).resolve()
            if index_path.parent != self.directory or not index_path.is_file():
                raise IfcIndexError(f"IFC index file is unavailable: {filename}")
            index = self._read_json(index_path)
            elements = index.get("elements")
            if (index.get("schemaVersion") != INDEX_SCHEMA_VERSION or index.get("modelKey") != key
                    or not isinstance(elements, list)):
                raise IfcIndexError(f"IFC index has an unsupported schema: {filename}")
            for element in elements:
                identity = element.get("identity") if isinstance(element, dict) else None
                if (not isinstance(identity, dict) or identity.get("modelKey") != key
                        or not isinstance(identity.get("globalId"), str) or not identity["globalId"]):
                    raise IfcIndexError(f"IFC index contains an invalid identity: {filename}")
                pair = (key, identity["globalId"])
                if pair in identities:
                    raise IfcIndexError(f"IFC index contains duplicate identity: {key}:{identity['globalId']}")
                identities.add(pair)
                records.append(self._normalise(element))
        self._records = records
        self._by_identity = {(row["model_key"], row["ifc_global_id"]): row for row in records}

    def records(self) -> list[dict[str, Any]]:
        self._load()
        return [row.copy() for row in self._records or []]

    def fresh_model_records(self, model_key: str) -> list[dict[str, Any]]:
        """Read a fresh, validated bundle; missing models are unavailable, not empty."""
        fresh = IfcIndexStore(self.directory)
        manifest = fresh._read_json(fresh.directory / "manifest.json")
        models = manifest.get("models")
        if not isinstance(models, list) or not any(isinstance(model, dict) and model.get("key") == model_key for model in models):
            raise IfcIndexError(f"IFC model index unavailable: {model_key}")
        model = next(model for model in models if isinstance(model, dict) and model.get('key') == model_key)
        records = [row for row in fresh.records() if row['model_key'] == model_key]
        if not isinstance(model.get('elementCount'), int) or model['elementCount'] != len(records):
            raise IfcIndexError(f"IFC model index is incomplete: {model_key}")
        return records

    def get(self, model_key: str, ifc_global_id: str) -> dict[str, Any] | None:
        self._load()
        row = (self._by_identity or {}).get((model_key, ifc_global_id))
        return row.copy() if row else None

    def resolve_mapping_identity(self, model_key: str, ifc_global_id: str) -> tuple[str, str] | None:
        """Mirror frontend overview handling without creating or changing a mapping."""
        self._load()
        if model_key != "building":
            return (model_key, ifc_global_id) if self.get(model_key, ifc_global_id) else None
        matches = [row for row in self._records or [] if row["model_key"] != "building" and row["ifc_global_id"] == ifc_global_id]
        return (matches[0]["model_key"], ifc_global_id) if len(matches) == 1 else None
