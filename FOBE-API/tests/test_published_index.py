import hashlib
import json
import pytest
import ifc_index_store
from ifc_index_store import IfcIndexError, published_index_bundle, local_index_bundle


def test_published_bundle_requires_valid_hash_and_model_identity(monkeypatch):
    source_hash = 'a' * 64
    index = {'schemaVersion': '1.0', 'modelKey': 'black', 'sourceSha256': source_hash, 'elementCount': 1, 'elements': [{'identity': {'modelKey': 'black', 'globalId': '0abcdefghijklmnopqrstu'}, 'name': 'Desk'}]}
    index_bytes = json.dumps(index).encode()
    manifest = {'schemaVersion': '1.0', 'generatedAt': '2026-01-01', 'models': [{'key': 'black', 'file': 'black.index.json', 'sourceSha256': source_hash, 'indexSha256': hashlib.sha256(index_bytes).hexdigest(), 'elementCount': 1}]}
    data = {'manifest.json': json.dumps(manifest).encode(), 'black.index.json': index_bytes}
    for key in ['building', 'white', 'foyer', 'research']:
        other = {**index, 'modelKey': key, 'elements': [{'identity': {'modelKey': key, 'globalId': '0abcdefghijklmnopqrstu'}, 'name': 'Desk'}]}
        raw = json.dumps(other).encode(); data[f'{key}.index.json'] = raw
        manifest['models'].append({'key': key, 'file': f'{key}.index.json', 'sourceSha256': source_hash, 'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': 1})
    data['manifest.json'] = json.dumps(manifest).encode()
    class Response:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return self.value[:limit]
    class Opener:
        def open(self, request, timeout): return Response(data[request.full_url.rsplit('/', 1)[-1]])
    monkeypatch.setattr(ifc_index_store, 'build_opener', lambda *args: Opener())
    bundle = published_index_bundle('https://example.invalid/index')
    assert bundle['models']['black'][0]['ifc_global_id'] == '0abcdefghijklmnopqrstu'
    data['black.index.json'] += b' '
    with pytest.raises(IfcIndexError): published_index_bundle('https://example.invalid/index')
    with pytest.raises(IfcIndexError): published_index_bundle('http://example.invalid/index')


@pytest.mark.parametrize('failure', ['manifest', 'model', 'incomplete', 'timeout', 'network'])
def test_invalid_or_unavailable_published_bundle_fails_closed(monkeypatch, failure):
    sha = 'a' * 64
    index = {'schemaVersion': '1.0', 'modelKey': 'wrong' if failure == 'model' else 'black', 'sourceSha256': sha, 'elementCount': 1, 'elements': [{'identity': {'modelKey': 'black', 'globalId': 'g'}}]}
    raw = json.dumps(index).encode()
    manifest = {'schemaVersion': 'invalid' if failure == 'manifest' else '1.0', 'generatedAt': '2026-01-01', 'models': [{'key': 'black', 'file': 'black.index.json', 'sourceSha256': sha, 'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': 2 if failure == 'incomplete' else 1}]}
    class Response:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return self.value[:limit]
    class Opener:
        def open(self, request, timeout):
            if failure == 'timeout': raise TimeoutError('timed out')
            if failure == 'network': raise OSError('unavailable')
            return Response(json.dumps(manifest).encode() if request.full_url.endswith('manifest.json') else raw)
    monkeypatch.setattr(ifc_index_store, 'build_opener', lambda *args: Opener())
    with pytest.raises(IfcIndexError): published_index_bundle('https://example.invalid/index')


def make_local_bundle(path):
    models = []
    for key in ['building', 'black', 'white', 'foyer', 'research']:
        source = 'a' * 64
        index = {'schemaVersion': '1.0', 'modelKey': key, 'sourceSha256': source, 'elementCount': 1, 'elements': [{'identity': {'modelKey': key, 'globalId': '0abcdefghijklmnopqrstu'}, 'name': 'Desk'}]}
        raw = json.dumps(index).encode()
        (path / f'{key}.index.json').write_bytes(raw)
        models.append({'key': key, 'file': f'{key}.index.json', 'sourceSha256': source, 'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': 1})
    (path / 'manifest.json').write_text(json.dumps({'schemaVersion': '1.0', 'generatedAt': '2026-01-01', 'models': models}), encoding='utf8')


def test_local_bundle_validates_hashes_and_complete_model_set(tmp_path):
    make_local_bundle(tmp_path)
    bundle = local_index_bundle(tmp_path)
    assert set(bundle['models']) == {'building', 'black', 'white', 'foyer', 'research'}
    assert bundle['models']['black'][0]['ifc_name'] == 'Desk'
    (tmp_path / 'black.index.json').write_text('{}', encoding='utf8')
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)


def test_local_bundle_rejects_missing_model_and_legacy_manifest(tmp_path):
    make_local_bundle(tmp_path)
    manifest = json.loads((tmp_path / 'manifest.json').read_text())
    manifest['models'].pop()
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)
    make_local_bundle(tmp_path)
    manifest = json.loads((tmp_path / 'manifest.json').read_text())
    del manifest['models'][0]['indexSha256']
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)


def test_configured_relative_local_directory_uses_project_root(tmp_path, monkeypatch):
    import main as api
    directory = tmp_path / 'published'
    directory.mkdir()
    make_local_bundle(directory)
    monkeypatch.setattr(api, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setenv('FOBE_PUBLISHED_IFC_INDEX_DIR', 'published')
    monkeypatch.setenv('FOBE_PUBLISHED_IFC_INDEX_URL', 'https://unused.invalid')
    assert api.load_verification_bundle()['models']['black'][0]['ifc_name'] == 'Desk'
    (directory / 'black.index.json').unlink()
    assert api.load_verification_bundle()['revision'] is None


def test_local_snapshot_detects_modification_and_missing_element(tmp_path):
    from mapping_change_detection import compare_sources
    make_local_bundle(tmp_path)
    current = local_index_bundle(tmp_path)['models']['black'][0]
    before = {'ifc': {**current, 'ifc_name': 'Previous desk'}, 'itemit': {'id': 'asset'}}
    result = compare_sources(before, {'ifc': current, 'itemit': {'id': 'asset'}}, {'ifc': True, 'itemit': True})
    assert result['status'] == 'PENDING_VERIFICATION'
    assert any(change['field'] == 'ifc_name' and change['latest'] == 'Desk' for change in result['changes'])
    result = compare_sources(before, {'ifc': None, 'itemit': {'id': 'asset'}}, {'ifc': True, 'itemit': True})
    assert result['status'] == 'IFC_DELETED'
    result = compare_sources(before, {'ifc': None, 'itemit': {'id': 'asset'}}, {'ifc': False, 'itemit': True})
    assert result['status'] == 'UNABLE_TO_VERIFY'


@pytest.mark.parametrize('bad_id', ['Concrete, Cast In Situ', '4abcdefghijklmnopqrstu', '0abcdefghijklmnopqrs!u'])
def test_hash_valid_local_bundle_rejects_invalid_identity(tmp_path, bad_id):
    make_local_bundle(tmp_path)
    path = tmp_path / 'black.index.json'
    index = json.loads(path.read_text())
    index['elements'][0]['identity']['globalId'] = bad_id
    raw = json.dumps(index).encode()
    path.write_bytes(raw)
    manifest_path = tmp_path / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    next(model for model in manifest['models'] if model['key'] == 'black')['indexSha256'] = hashlib.sha256(raw).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)
