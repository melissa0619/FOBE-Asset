import test from 'node:test';
import assert from 'node:assert/strict';
import { runRefresh } from '../src/refresh-workflow.js';

test('unauthorized refresh remains read-only', async () => {
  const result = await runRefresh({ capability: async () => ({ available: false }), start: () => { throw Error('must not start'); } });
  assert.equal(result.mode, 'read-only');
});

test('polls progress until the real summary arrives', async () => {
  const seen = [];
  const result = await runRefresh({ capability: async () => ({ available: true }), start: async () => ({ job_id: '1', status: 'SYNCING_ITEMIT' }), status: async () => ({ job_id: '1', status: 'COMPLETED', summary: { requiring_review: 2 } }), wait: async () => {}, onStatus: job => seen.push(job.status) });
  assert.deepEqual(seen, ['SYNCING_ITEMIT', 'COMPLETED']);
  assert.equal(result.job.summary.requiring_review, 2);
});

test('propagates a status error rather than claiming success', async () => {
  await assert.rejects(runRefresh({ capability: async () => ({ available: true }), start: async () => ({ job_id: '1', status: 'RUNNING' }), status: async () => { throw Error('offline'); }, wait: async () => {} }), /offline/);
});

test('a lost refresh job does not start a second synchronization', async () => {
  let starts = 0;
  await assert.rejects(runRefresh({ capability: async () => ({ available: true }), start: async () => { starts++; return { job_id: 'one', status: 'RUNNING' }; }, status: async () => { throw Object.assign(Error('lost'), { status: 404 }); }, wait: async () => {} }), /lost/);
  assert.equal(starts, 1);
});

test('continues polling while a scheduled sync finishes, then retrieves and checks sources', async () => {
  const statuses = ['WAITING_FOR_SYNC', 'RETRIEVING_IFC', 'CHECKING_MAPPINGS', 'COMPLETED'];
  const seen = [];
  let index = 0;
  const result = await runRefresh({ capability: async () => ({ available: true }), start: async () => ({ job_id: '1', status: statuses[index] }), status: async () => ({ job_id: '1', status: statuses[++index] }), wait: async () => {}, onStatus: job => seen.push(job.status) });
  assert.deepEqual(seen, statuses);
  assert.equal(result.job.status, 'COMPLETED');
});
