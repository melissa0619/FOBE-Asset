import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { mappingDisplayName, fullIfcDisplayName } from '../src/mapping-presentation.js';

test('saved mapping names take precedence even when equal to the asset name', () => {
  const asset = { name: 'Desk' }, element = { name: 'Long IFC element name' };
  assert.equal(mappingDisplayName({ display_name: 'Desk', display_name_source: 'AUTO' }, asset, element), 'Desk');
  assert.equal(mappingDisplayName({ display_name: '  Custom: label  ' }, asset, element), '  Custom: label  ');
  assert.equal(fullIfcDisplayName({}, element), 'Long IFC element name');
});

test('missing saved names use the existing shortest source fallback', () => {
  assert.equal(mappingDisplayName({ display_name: '   ' }, { name: 'Asset' }, { name: 'Long IFC' }), 'Asset');
  assert.equal(mappingDisplayName({}, { name: 'Long asset' }, { name: 'IFC' }), 'IFC');
  assert.equal(mappingDisplayName({}, null, null), 'Unnamed mapped asset');
});

test('confirmed IFC presentation uses verified values, not latest source names', () => {
  assert.equal(fullIfcDisplayName({ ifc_verified_available: true, ifc_name: 'Verified IFC name' }, { name: 'Current IFC name' }), 'Verified IFC name');
  assert.equal(fullIfcDisplayName({ ifc_verified_available: false }, { name: 'Current IFC name' }), '');
  assert.equal(mappingDisplayName({ display_name: 'Custom mapping', ifc_verified_available: true, ifc_name: 'Verified IFC name' }, { name: 'Current asset' }, { name: 'Current IFC name' }), 'Custom mapping');
});
