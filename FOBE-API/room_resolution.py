"""Validated physical room registry and exact itemit location resolution."""
import json
import re
from pathlib import Path

REGISTRY_PATH = Path(__file__).resolve().parents[1] / 'config' / 'rooms.json'

class RoomRegistryError(ValueError):
    pass

def normalize(value):
    return ' '.join(value.casefold().split())

def load_registry(path=REGISTRY_PATH):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        entries = data['rooms']
        if not isinstance(entries, list) or not entries:
            raise ValueError('rooms must be a non-empty list')
        keys, names, tokens = set(), set(), {}
        for room in entries:
            if not isinstance(room, dict): raise ValueError('room must be an object')
            key, name, code, aliases = (room.get(x) for x in ('modelKey','displayName','roomCode','locationAliases'))
            if not all(isinstance(v,str) and v.strip() for v in (key,name,code)) or key != key.strip() or key == 'building': raise ValueError('invalid room fields')
            if not re.fullmatch(r'[a-z][a-z0-9_-]*', key) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*', code.strip()): raise ValueError('invalid model key or room code')
            if key in keys or normalize(name) in names: raise ValueError('duplicate model key or room name')
            keys.add(key)
            names.add(normalize(name))
            if not isinstance(aliases,list) or not aliases or any(not isinstance(a,str) or not a.strip() for a in aliases): raise ValueError('invalid aliases')
            local = set()
            for value in [code, *aliases]:
                token = normalize(value)
                if ',' in token or token in local or token in tokens: raise ValueError('duplicate or conflicting room token')
                local.add(token); tokens[token] = key
        return entries
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise RoomRegistryError('Room configuration is missing or invalid') from exc

def resolve_location(location, rooms=None):
    rooms = load_registry() if rooms is None else rooms
    if not isinstance(location,str) or not location.strip(): return {'status':'missing','modelKey':None}
    parts = {normalize(part) for part in location.split(',') if part.strip()}
    codes = {room['modelKey'] for room in rooms if normalize(room['roomCode']) in parts}
    aliases = {room['modelKey'] for room in rooms if any(normalize(a) in parts for a in room['locationAliases'])}
    if len(codes) > 1 or len(aliases) > 1 or (codes and aliases and codes != aliases): return {'status':'ambiguous','modelKey':None}
    if len(codes) != 1 or codes != aliases: return {'status':'unrecognized','modelKey':None}
    return {'status':'resolved','modelKey':next(iter(codes))}

def resolve_room(location):
    return resolve_location(location)['modelKey']

def room_compatibility(model_key, location):
    rooms = load_registry()
    if model_key not in {r['modelKey'] for r in rooms}: return 'unknown'
    result = resolve_location(location, rooms)
    return 'unknown' if result['status'] != 'resolved' else 'same' if result['modelKey'] == model_key else 'mismatch'
