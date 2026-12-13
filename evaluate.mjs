// Node 20+. Evaluate labelled development fixtures on an already-running API.
// Usage: node evaluate.mjs [rules|agent|pilot|duet|council|qwen]
import {randomUUID} from 'node:crypto';
import {readFileSync, writeFileSync, mkdirSync} from 'node:fs';
import {setTimeout as delay} from 'node:timers/promises';

const mode = process.argv[2] ?? 'rules';
if (!['rules', 'agent', 'pilot', 'duet', 'council', 'qwen'].includes(mode)) {
  throw Error('Pass a supported diagnosis mode');
}
const port = Number(process.env.TL_PORT ?? '8887');
if (!Number.isInteger(port) || port < 1 || port > 65535) throw Error('Invalid TL_PORT');
const root = 'http://127.0.0.1:' + port + '/api/';
async function json(path, opts = {}) {
  const response = await fetch(root + path, {signal: AbortSignal.timeout(15000), ...opts});
  if (!response.ok) throw Error(path + ' HTTP ' + response.status);
  return response.json();
}
const out = new URL('./reports/', import.meta.url);
mkdirSync(out, {recursive: true});
const labels = JSON.parse(readFileSync(new URL('./cases/labels.json', import.meta.url), 'utf8'));
const fixtures = await json('samples');
const items = [];
for (const label of labels) {
  const sample = fixtures[Number.parseInt(label.file, 10)];
  if (!sample) throw Error('Missing fixture ' + label.file);
  const start = Date.now();
  let job = await json('jobs?mode=' + mode, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'Idempotency-Key': randomUUID()},
    body: JSON.stringify(sample),
  });
  while (['QUEUED', 'RUNNING'].includes(job.status) && Date.now() - start < 720000) {
    await delay(250);
    job = await json('jobs/' + job.id);
  }
  const ms = Date.now() - start;
  const events = await json('jobs/' + job.id + '/history');
  const finding = job.report?.finding;
  const status = ['QUEUED', 'RUNNING'].includes(job.status) ? 'TIMEOUT' : job.status;
  const row = {
    input: label.file, id: job.id, status, expected: label.label, actual: finding?.label ?? null,
    labelMatch: finding?.label === label.label,
    requiredCitations: label.required.every(ref => finding?.evidence.includes(ref)),
    guardUsed: events.some(e => e.name === 'guard'), ms,
    events: events.map(e => e.name), report: job.report, error: job.error,
  };
  items.push(row);
  const summary = {
    total: items.length, complete: items.filter(x => x.status === 'SUCCEEDED').length,
    correctLabel: items.filter(x => x.labelMatch).length,
    requiredCitations: items.filter(x => x.requiredCitations).length,
    guardUsed: items.filter(x => x.guardUsed).length,
  };
  console.log(label.file, JSON.stringify(summary));
  writeFileSync(new URL('evaluation-' + mode + '.json', out), JSON.stringify({mode, summary, items}, null, 2));
}
if (!items.length || items.some(x => x.status !== 'SUCCEEDED' || !x.labelMatch || !x.requiredCitations)) {
  process.exitCode = 1;
}
