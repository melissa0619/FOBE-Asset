export async function runRefresh({ capability, start, status, onStatus = () => {}, wait = ms => new Promise(resolve => setTimeout(resolve, ms)), attempts = 1200 }) {
  const access = await capability();
  if (!access?.available) return { mode: 'read-only' };
  let job = await start();
  for (let count = 0; count < attempts; count += 1) {
    onStatus(job);
    if (['COMPLETED', 'PARTIALLY_COMPLETED', 'FAILED'].includes(job.status)) return { mode: 'job', job };
    await wait(2000);
    job = await status(job.job_id);
  }
  throw new Error('Refresh status polling timed out. The server job may still be running.');
}
