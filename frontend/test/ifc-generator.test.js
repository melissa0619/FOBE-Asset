import test from 'node:test';
import assert from 'node:assert/strict';
import { indexIfc } from '../../scripts/generate-ifc-index.mjs';

const header = "FILE_SCHEMA(('IFC4'));";
const guid = '0abcdefghijklmnopqrstu';
const typeGuid = '1abcdefghijklmnopqrstu';

test('IFC schema excludes styles and retains physical objects and legitimate type definitions', () => {
  const source = `${header}#1=IFCBUILDINGELEMENTPROXY('${guid}',$,'Desk',$,$);#2=IFCSURFACESTYLE('Concrete, Cast In Situ',.BOTH.,());#3=IFCBUILDINGELEMENTPROXYTYPE('${typeGuid}',$,'Desk type',$,$);`;
  const elements = indexIfc(source, 'black');
  assert.deepEqual(elements.map(e => [e.ifcType, e.identity.globalId]), [['IFCBUILDINGELEMENTPROXY', guid], ['IFCBUILDINGELEMENTPROXYTYPE', typeGuid]]);
});

test('invalid compressed IDs and duplicate identities fail rather than silently disappearing', () => {
  for (const invalid of ['Concrete, Cast In Situ', '4abcdefghijklmnopqrstu', '0abcdefghijklmnopqrs!u']) {
    assert.throws(() => indexIfc(`${header}#1=IFCBUILDINGELEMENTPROXY('${invalid}',$,'Desk',$,$);`, 'black'), /Invalid IFC GlobalId/);
  }
  assert.throws(() => indexIfc(`${header}#1=IFCBUILDINGELEMENTPROXY('${guid}',$,'A',$,$);#2=IFCBUILDINGELEMENTPROXY('${guid}',$,'B',$,$);`, 'black'), /Duplicate IFC GlobalId/);
});

test('unsupported schema is not interpreted as a complete model', () => {
  assert.throws(() => indexIfc("FILE_SCHEMA(('UNKNOWN'));", 'black'), /Unsupported or missing IFC schema/);
});
