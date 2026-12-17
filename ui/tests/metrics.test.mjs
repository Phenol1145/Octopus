import test from 'node:test';
import assert from 'node:assert/strict';
import { MetricBuffer, renderMetrics } from '../src/metrics.ts';

const job = { job_id: 'one', status: 'running', gpu_indices: [0] };
const frame = (checked_at, usage, uuid = 'A', cost = null) => ({
  checked_at, jobs: [job], metrics: { one: {
    gpus: [{ index: 0, uuid, utilization_gpu_pct: usage }], training: {}, cost,
  } },
});
const render = buffer => renderMetrics(job, buffer, String);
const path = buffer => render(buffer).match(/class="trace-line" d="([^"]+)"/)?.[1];

test('history is bounded by time and count and discarded when a job ends', () => {
  const buffer = new MetricBuffer();
  for (let i = 0; i < 125; i++) buffer.record(frame(i, 15));
  assert.equal(buffer.get('one').samples.length, 120);
  buffer.record(frame(724, 0));
  buffer.record(frame(724, 2));
  buffer.record(frame(720, 100));
  assert.deepEqual(buffer.get('one').samples.map(s => s.at), [124,724]);
  assert.equal(buffer.get('one').samples.at(-1).data.gpus[0].utilization_gpu_pct, 2);
  buffer.record({ checked_at: 734, jobs: [{ ...job, status: 'succeeded' }] });
  assert.equal(buffer.get('one'), undefined);
});

test('zero is a point, missing readings and long gaps break the path, UUID changes reset it', () => {
  const buffer = new MetricBuffer();
  for (const [at, usage] of [[0,0],[10,3],[20,null],[30,23],[40,0],[80,20]]) {
    buffer.record(frame(at, usage));
  }
  assert.equal(path(buffer).replace(/[^ML]/g, ''), 'MLMLM');
  buffer.record(frame(90, 88, 'B'));
  assert.equal(path(buffer), 'M320.00 12.00');
  assert.doesNotMatch(render(buffer), /NaN|Infinity/);
});

test('different currencies and job vs. node charges do not share a curve', () => {
  const buffer = new MetricBuffer();
  const cost = {amount: 4, scope: 'node', currency: 'USD'};
  buffer.record(frame(0, 0, 'A', {...cost, currency:'CNY'}));
  buffer.record(frame(10, 0, 'A', {...cost, scope:'job'}));
  buffer.record(frame(20, 0, 'A', cost));
  buffer.record(frame(30, 0, 'A', {...cost, amount:5}));
  buffer.choose('one', 'plot:cost');
  assert.equal(path(buffer).replace(/[^ML]/g, ''), 'ML');
  assert.match(render(buffer), /节点同期费用/);
});

test('an isolated point before a pause stays visible', () => {
  const buffer = new MetricBuffer();
  buffer.record(frame(100, 28));
  buffer.record(frame(160, 39));
  assert.equal((render(buffer).match(/<circle /g) || []).length, 2);
});

test('a failed query on an unassigned job retains prior devices without reusing stale readings', () => {
  const buffer = new MetricBuffer();
  const unbound = { ...job, gpu_indices: [] };
  buffer.record(frame(0, 92));
  buffer.record(frame(10, 91));
  buffer.record({ checked_at: 20, jobs: [unbound], metrics: {one: { gpus: [], training: {} }} });
  const html = renderMetrics(unbound, buffer, String);
  assert.match(html, /trace-line/);
  assert.match(html, /GPU 0<\/span>\s*<span>—<\/span>/);
  assert.match(html, /未指定 GPU/);
});
