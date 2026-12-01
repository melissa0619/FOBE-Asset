import test from 'node:test';
import assert from 'node:assert/strict';
import { configureRooms, effectiveRoom, resolveRoom, roomCompatibility } from '../src/room-resolution.js';
import { readFileSync } from 'node:fs';
configureRooms(JSON.parse(readFileSync(new URL('../../config/rooms.json', import.meta.url), 'utf8').replace(/^\uFEFF/, '')).rooms);
test('rooms use exact components and reject conflicts', () => {
  for (const [text, expected] of [['Black Box, D108C, BIM Centre','black'], ['BIM Centre, D108C, Black Box','black'], ['BIM Centre, D108G, White Box','white'], ['White Box, D108G, BIM Centre Room','white'], ['Research Room, D108B, BIM Centre','research'], ['BIM Centre, D108B, Research Room','research'], ['BIM Centre, D108, Foyer','foyer'], ['D108C',null], ['D108',null], ['Black Box, D108G',null], ['Black Box extended',null], ['',null]]) assert.equal(resolveRoom(text), expected);
  assert.equal(roomCompatibility('foyer', 'Black Box, D108C'), 'mismatch');
});
test('active element takes priority over model and overview does not select a room', () => {
  assert.equal(effectiveRoom('black', 'foyer'), 'black');
  assert.equal(effectiveRoom(null, 'white'), 'white');
  assert.equal(effectiveRoom(null, 'building'), null);
  assert.equal(effectiveRoom('building', 'black'), null);
  assert.equal(effectiveRoom(null, ''), null);
});
