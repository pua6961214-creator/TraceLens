// Node 20+. Verify a running loopback workbench. Never starts or stops the app.
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {randomUUID} from 'node:crypto';
import {setTimeout as delay} from 'node:timers/promises';
import {fileURLToPath} from 'node:url';

const port = Number(process.env.TL_PORT ?? '8887');
assert.ok(Number.isInteger(port) && port > 0 && port <= 65535, 'Invalid TL_PORT');
const root = 'http://127.0.0.1:' + port;
const api = root + '/api/';
const get = async (path, opts = {}) => {
  const res = await fetch(api + path, {...opts, signal: AbortSignal.timeout(12000)});
  assert.ok(res.ok, path + ' HTTP ' + res.status);
  return res.json();
};

async function complete(id) {
  for (let i = 0; i < 200; i++) {
    const job = await get('jobs/' + id);
    if (!['QUEUED', 'RUNNING'].includes(job.status)) {
      assert.equal(job.status, 'SUCCEEDED', job.error || 'Expected a successful task');
      return job;
    }
    await delay(125);
  }
  throw Error('No terminal status within polling window');
}

// Close a subscription after one frame. Reconnect with the last accepted ID.
async function readEvents(path, headers = {}, limit = Infinity) {
  const response = await fetch(api + path, {headers, signal: AbortSignal.timeout(10000)});
  assert.ok(response.ok);
  assert.match(response.headers.get('content-type'), /^text\/event-stream/);
  const rows = [];
  let pending = '';
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    pending += chunk;
    const frames = pending.split(/\r?\n\r?\n/);
    pending = frames.pop();
    for (const frame of frames) {
      const data = frame.match(/^data:\s*(.+)$/m);
      if (!data) continue;
      const event = JSON.parse(data[1]);
      const id = frame.match(/^id:\s*(\d+)/m);
      assert.equal(Number(id?.[1]), event.seq);
      rows.push(event);
      if (rows.length === limit) return rows;
    }
  }
  return rows;
}

function bridge(requests) {
  const packets = requests.map((req, i) => JSON.stringify({jsonrpc: '2.0', id: i+1, ...req}));
  const processResult = spawnSync(process.execPath, [fileURLToPath(new URL('./mcp/stdio.mjs', import.meta.url))], {
    input: packets.join('\n') + '\n', encoding: 'utf8', windowsHide: true, timeout: 30000,
  });
  assert.ifError(processResult.error);
  assert.equal(processResult.status, 0, processResult.stderr);
  const replies = processResult.stdout.trim().split(/\r?\n/).map(line => JSON.parse(line));
  assert.equal(replies.length, requests.length);
  for (const [i, response] of replies.entries()) {
    assert.equal(response.id, i+1);
    assert.equal(response.jsonrpc, '2.0');
    assert.ok(response.result);
  }
  return replies.map(r => r.result);
}

const health = await get('health');
assert.equal(health.status, 'UP');
assert.match(health.runtime, /LangGraph/i);
assert.ok(['SQLite', 'MySQL'].includes(health.storage));
assert.match(await (await fetch(root + '/', {signal: AbortSignal.timeout(10000)})).text(), /TraceLens/);
assert.ok((await get('samples')).length);

const sample = {title: 'Python 依赖检查', log: "ModuleNotFoundError: No module named 'tracelens_missing_demo'", diff: '', tests: ''};
const delivery = randomUUID();
const options = {
  method: 'POST',
  headers: {'Content-Type': 'application/json', 'Idempotency-Key': delivery},
  body: JSON.stringify(sample),
};
const jobs = await Promise.all(Array.from({length: 20}, () => get('jobs?mode=rules', options)));
const id = jobs[0].id;
assert.ok(id && jobs.every(job => job.id === id));
const conflict = await fetch(api + 'jobs?mode=rules', {
  ...options, body: JSON.stringify({...sample, title: 'changed'}), signal: AbortSignal.timeout(10000),
});
assert.equal(conflict.status, 409);
await conflict.text();
const done = await complete(id);
assert.equal(done.report.finding.label, 'dependency');
assert.ok(done.report.finding.evidence.includes('L1'));
const path = 'jobs/' + id;
const history = await get(path + '/history');
for (const name of ['read_log', 'done']) {
  assert.equal(history.filter(e => e.name === name).length, 1);
}
const first = await readEvents(path + '/events', {}, 1);
assert.deepEqual(first, history.slice(0, 1));
const cursor = first[0].seq;
const rest = await readEvents(path + '/events?after=0', {'Last-Event-ID': String(cursor)});
assert.deepEqual(rest, history.slice(1));
assert.deepEqual(await readEvents(path + '/events?after=' + cursor), rest);
assert.deepEqual(await get(path + '/history?after=' + cursor), rest);

const tool = (name, args) => ({method: 'tools/call', params: {name, arguments: args}});
const [init, list, submitted, report, trace, invalid] = bridge([
  {method: 'initialize', params: {protocolVersion: '2025-06-18', capabilities: {}, clientInfo: {name: 'probe', version: '1'}}},
  {method: 'tools/list'},
  tool('submit_ci', {...sample, mode: 'rules', delivery}),
  tool('get_ci_report', {id}),
  tool('get_ci_trace', {id}),
  tool('submit_ci', {...sample, mode: 'repair'}),
]);
assert.equal(init.protocolVersion, '2025-06-18');
assert.deepEqual(list.tools.map(t => t.name).sort(), ['get_ci_report', 'get_ci_trace', 'submit_ci']);
for (const r of [submitted, report, trace]) assert.ok(!r.isError, r.content[0].text);
assert.equal(JSON.parse(submitted.content[0].text).id, id);
assert.deepEqual(JSON.parse(report.content[0].text), done);
assert.deepEqual(JSON.parse(trace.content[0].text), history);
assert.equal(invalid.isError, true);
console.log(JSON.stringify({runtime: health.runtime, storage: health.storage, requests: jobs.length,
  job: id, events: history.map(e => e.name), replayed: rest.length, mcpTools: list.tools.length, status: 'PASS'}));
