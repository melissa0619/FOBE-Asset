import test from 'node:test';
import assert from 'node:assert/strict';
import { matchesReview, canVerify, displayValue, createVerificationAction } from '../src/change-review.js';

const row = { model_key: 'black', ifc_global_id: 'gid', itemit_item_id: 'uuid', display_name: '  Custom:name  ', verification_status: 'PENDING_VERIFICATION', source_revision: 'revision', detected_sources: { ifc: { name: 'New' }, itemit: { name: 'Asset' } } };
test('filters persisted reviews and searches identifiers and complete custom names', () => {
  assert.ok(matchesReview(row, 'modified', 'gid'));
  assert.ok(matchesReview(row, 'all', 'custom:name'));
  assert.ok(matchesReview({ ...row, verification_status: 'IFC_DELETED' }, 'deleted'));
  assert.ok(matchesReview({ ...row, verification_status: 'UNABLE_TO_VERIFY' }, 'unavailable'));
  assert.ok(matchesReview({ ...row, restored_sources: ['ifc'] }, 'unavailable'));
  assert.equal(matchesReview(row, 'deleted'), false);
});
test('grouped filters match deleted and unavailable source states', () => {
  for (const [filter, status] of [['modified', 'PENDING_VERIFICATION'], ['deleted', 'ITEMIT_DELETED'], ['deleted', 'IFC_DELETED'], ['deleted', 'BOTH_DELETED'], ['unavailable', 'UNABLE_TO_VERIFY']]) {
    assert.equal(matchesReview({ ...row, verification_status: status }, filter), true);
    assert.equal(matchesReview({ ...row, verification_status: status }, filter, 'not-present'), false);
  }
  assert.equal(matchesReview({ ...row, detected_changes: [{ type: 'RESTORED' }] }, 'unavailable'), true);
  assert.equal(matchesReview({ ...row, detected_changes: [{ type: 'RESTORED' }] }, 'modified'), false);
  assert.equal(matchesReview({ ...row, unavailable_sources: ['itemit'] }, 'unavailable'), true);
  assert.equal(matchesReview({ ...row, verification_status: 'BASELINE_REQUIRED' }, 'modified'), false);
});
test('verification requires permission and two available nondeleted sources', () => {
  assert.ok(canVerify(row, { can_verify: true }));
  assert.ok(canVerify({ ...row, verification_status: 'BASELINE_REQUIRED' }, { can_verify: true }));
  assert.equal(canVerify({ ...row, verification_status: 'IFC_DELETED' }, { can_verify: true }), false);
  assert.equal(canVerify({ ...row, verification_status: 'UNABLE_TO_VERIFY' }, { can_verify: true }), false);
  assert.equal(canVerify(row, { can_read: true, can_verify: false }), false);
  assert.equal(displayValue([{ name: 'Asset', id: '1' }]), 'name: Asset; id: 1');
});
test('confirmation, cancellation, successful verification and duplicate protection', async () => {
  let calls = 0; let release; const barrier = new Promise(resolve => { release = resolve; });
  const action = createVerificationAction({ confirm: () => true, verify: async data => { calls++; assert.equal(data.source_revision, 'revision'); await barrier; }, reload: async () => {} });
  const first = action(row); assert.equal((await action(row)).status, 'busy'); release(); assert.equal((await first).status, 'verified'); assert.equal(calls, 1);
  const cancel = createVerificationAction({ confirm: () => false, verify: () => { throw Error('not called'); }, reload: async () => {} });
  assert.equal((await cancel(row)).status, 'cancelled');
});
test('stale revision reloads without resubmitting', async () => {
  let calls = 0, reloads = 0;
  const action = createVerificationAction({ confirm: () => true, verify: async () => { calls++; throw Object.assign(Error('stale'), { status: 409 }); }, reload: async () => { reloads++; } });
  assert.equal((await action(row)).status, 'stale'); assert.equal(calls, 1); assert.equal(reloads, 1);
});
