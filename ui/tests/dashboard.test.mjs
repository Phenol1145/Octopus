import test from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { buildSync } from 'esbuild';

const script = buildSync({
  entryPoints: [fileURLToPath(new URL('../src/app.ts', import.meta.url))],
  bundle: true, write: false, format: 'cjs', external: ['@modelcontextprotocol/ext-apps'],
}).outputFiles[0].text;

// Run the actual dashboard with only its host and browser boundaries replaced.
async function dashboard(respond) {
  const root = {};
  const events = {};
  const copied = [];
  const timers = new Map();
  let n = 0;
  class App {
    async connect() {}
    getHostCapabilities() { return {}; }
    getHostContext() { return {}; }
    async callServerTool(request) { return respond(request); }
  }
  const document = {
    getElementById: () => root,
    addEventListener: (name, handler) => { events[name] = handler; },
  };
  vm.runInNewContext(script, {
    setTimeout(fn, delay) { timers.set(++n, { fn, delay }); return n; },
    clearTimeout(id) { timers.delete(id); },
    document, require: () => ({ App }), console,
    navigator: { clipboard: { writeText: async value => copied.push(value) } },
  });
  await setImmediate();
  const click = attrs => events.click({ target: { closest: () => ({ getAttribute: key => attrs[key] }) } });
  return {
    html: () => root.innerHTML, copied,
    async visible(on) {
      document.hidden = !on;
      events.visibilitychange();
      await setImmediate();
    },
    timers,
    async tick() {
      const [id, {fn}] = [...timers][0];
      timers.delete(id);
      fn();
      await setImmediate();
    },
    tab: name => click({ 'data-tab': name }),
    action: (name, id) => click({ 'data-action': name, 'data-node': 'gpu1', 'data-job': id }),
    setJob: (key, value) => events.input({ target: { getAttribute: attr => attr === 'data-job-field' && key, value } }),
  };
}

test('manual shutdown reports command outcome without claiming provider billing stopped', async () => {
  let fail = true;
  const ui = await dashboard(({ name }) => {
    const snapshot = {
      nodes: [{ node_id: 'gpu1', provider: 'custom' }],
      cost: { sessions: fail ? [{ state: 'active', node_id: 'gpu1' }] : [] },
    };
    if (name === 'octopus_app_refresh' || name === 'octopus_app_monitor') return { structuredContent: snapshot };
    assert.equal(name, 'octopus_app_shutdown_node');
    return {
      isError: fail, structuredContent: snapshot,
      content: [{ type: 'text', text: fail ? '关机未确认' : '请在云平台核对费用' }],
    };
  });
  await ui.tab('nodes');
  await ui.action('shutdown-node');
  assert.match(ui.html(), /关机未确认/);
  assert.match(ui.html(), /停止本地记账/);
  fail = false;
  await ui.action('shutdown-node');
  assert.match(ui.html(), /请在云平台核对费用/);
  assert.doesNotMatch(ui.html(), /停止本地记账/);
});

test('idle shutdown errors surface independently of the regular idle warning', async () => {
  const ui = await dashboard(() => ({ structuredContent: {
    idle_alerts: [{ node_id: 'gpu1', alert: true, idle_minutes: 15, shutdown: { ok: false } }],
  } }));
  assert.match(ui.html(), /gpu1.*关机未确认/);
});

test('fallback templates do not opt users into unattended shutdown', async () => {
  const ui = await dashboard(() => ({ structuredContent: {} }));
  await ui.tab('nodes');
  await ui.action('toggle-add-node');
  assert.match(ui.html(), /id="inp-auto-shutdown"/);
  assert.doesNotMatch(ui.html(), /id="inp-auto-shutdown"[^>]*checked/);
});

test('pairing requires an explicit reveal and ignores replies after leaving the panel', async () => {
  let finish;
  const ui = await dashboard(({ name }) => {
    if (name === 'octopus_app_reveal_bridge_token') {
      return new Promise(resolve => { finish = () => resolve({ _meta: { 'octopus/bridgeToken': 'test-code' } }); });
    }
    return { structuredContent: { bridge: { running: true, token: 'legacy-code' } } };
  });
  await ui.tab('storage');
  assert.equal(finish, undefined);
  assert.doesNotMatch(ui.html(), /legacy-code|test-code/);
  const reveal = ui.action('toggle-bridge-token');
  finish();
  await reveal;
  assert.match(ui.html(), /test-code/);
  await ui.action('copy-bridge-token');
  assert.deepEqual(ui.copied, ['test-code']);
  await ui.action('toggle-bridge-token');
  assert.doesNotMatch(ui.html(), /test-code/);
  const stale = ui.action('toggle-bridge-token');
  await ui.tab('nodes');
  await ui.tab('storage');
  finish();
  await stale;
  assert.doesNotMatch(ui.html(), /test-code/);
});

const running = { job_id: 't1', node_id: 'gpu1', name: 'decoder training', status: 'running',
  started_at: 1731160000, gpu_indices: [0, 2] };
const nodes = [{ node_id: 'gpu1', role: 'direct', provider: 'custom' }];
const snapshot = jobs => ({ structuredContent: { jobs, nodes, checked_at: Date.now() / 1000 } });

test('monitor is home, prioritizes running jobs and updates without input', async () => {
  const past = { ...running, job_id: 't2', name: 'old job', status: 'succeeded' };
  let status = 'running';
  const ui = await dashboard(() => snapshot([{ ...running, status }, past]));
  assert.match(ui.html(), /decoder training/);
  assert.ok(ui.html().indexOf('decoder training') < ui.html().indexOf('old job'));
  assert.equal(ui.timers.size, 1);
  assert.equal([...ui.timers.values()][0].delay, 10000);
  status = 'failed';
  await ui.tick();
  assert.match(ui.html(), /失败/);
  assert.doesNotMatch(ui.html(), /data-action="stop-job"/);
  await ui.visible(false);
  assert.equal(ui.timers.size, 0);
  status = 'running';
  await ui.visible(true);
  assert.match(ui.html(), /data-action="stop-job"/);
});

test('creation is isolated and ignores delayed monitor responses', async () => {
  let complete;
  const ui = await dashboard(({ name }) => name === 'octopus_app_monitor'
    ? new Promise(resolve => { complete = resolve; }) : snapshot([running]));
  await ui.action('new-job');
  assert.match(ui.html(), /data-job-field="command"/);
  assert.doesNotMatch(ui.html(), /decoder training|data-node-field=/);
  complete(snapshot([]));
  await setImmediate();
  assert.equal(ui.timers.size, 0);
  assert.match(ui.html(), /data-job-field="command"/);
  await ui.action('toggle-add-node');
  assert.match(ui.html(), /data-node-field=/);
  assert.doesNotMatch(ui.html(), /decoder training|data-job-field=/);
});

test('monitor preserves last known data on errors and retries, with an explicit pause', async () => {
  let error = false;
  const ui = await dashboard(() => {
    if (error) throw new Error('offline');
    return snapshot([running]);
  });
  error = true;
  await ui.tick();
  assert.match(ui.html(), /更新失败/);
  assert.match(ui.html(), /decoder training/);
  assert.equal(ui.timers.size, 1);
  await ui.action('pause-monitor');
  assert.equal(ui.timers.size, 0);
  error = false;
  await ui.action('pause-monitor');
  await setImmediate();
  assert.equal(ui.timers.size, 1);
  assert.doesNotMatch(ui.html(), /更新失败/);
});

test('only the open log follows updates and requests do not overlap', async () => {
  let resolveLog;
  const calls = [];
  const ui = await dashboard(({ name, arguments: args }) => {
    if (name === 'octopus_app_monitor') calls.push(args.log_job_id);
    if (args.log_job_id) return new Promise(resolve => { resolveLog = resolve; });
    return snapshot([running]);
  });
  await ui.action('tail-job', 't1');
  await ui.action('refresh-monitor');
  await ui.action('tail-job', 't1');
  assert.deepEqual(calls, [undefined, 't1']);
  resolveLog({ structuredContent: { jobs: [running], log_job_id: 't1', log_output: 'late-log' } });
  await setImmediate();
  assert.deepEqual(calls, [undefined, 't1', undefined]);
  assert.doesNotMatch(ui.html(), /late-log/);
  assert.equal(ui.timers.size, 1);
});

test('a task draft survives adding a node and submission goes back to monitoring', async () => {
  const requests = [];
  let jobs = [];
  const ui = await dashboard(({ name, arguments: args }) => {
    if (name === 'octopus_app_launch_job') {
      requests.push(args);
      jobs = [running];
      return { structuredContent: { ...snapshot(jobs).structuredContent, launched_job_id: 't1' } };
    }
    return snapshot(jobs);
  });
  await ui.action('new-job');
  ui.setJob('node_id', 'gpu1');
  ui.setJob('command', 'python train.py');
  await ui.action('toggle-add-node');
  await ui.action('back');
  assert.match(ui.html(), /python train.py/);
  await ui.action('submit-job');
  await setImmediate();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].command, 'python train.py');
  assert.match(ui.html(), /decoder training/);
  assert.doesNotMatch(ui.html(), /data-job-field/);
  assert.equal(ui.timers.size, 1);
});
