import test from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { buildSync } from 'esbuild';

const script = buildSync({
  entryPoints: [fileURLToPath(new URL('../src/chatgpt.ts', import.meta.url))],
  bundle: true, write: false, format: 'cjs', external: ['@modelcontextprotocol/ext-apps'],
}).outputFiles[0].text;

function result(demo, checked_at = 100) {
  const card = index => ({ index, utilization_gpu_pct: 80 + index, uuid: 'u' + index });
  const metrics = { t1: { gpus: [card(0), card(1)], training: {loss: 1 / checked_at}, cost: null } };
  return {
    _meta: { metric_history: [{ checked_at: checked_at - 10, metrics }] },
    structuredContent: {
      demo, checked_at, metrics,
      jobs: [{ job_id: 't1', name: 'Train <model>', node_id: 'gpu01', status: 'running', started_at: 10,
        gpu_indices: [0, 1], command: 'SECRET-COMMAND', auto_shutdown: true }],
      log_output: 'SECRET-LOG',
    },
  };
}

async function widget(initial, respond) {
  const events = {}, root = {}, calls = [], timers = new Map();
  let app, id = 0;
  class App {
    constructor() { app = this; }
    async connect() { if (initial) this.ontoolresult(initial); }
    getHostContext() { return {}; }
    async callServerTool(params) {
      calls.push(JSON.parse(JSON.stringify(params)));
      return respond();
    }
  }
  const document = {
    getElementById: () => root,
    addEventListener(name, handler) { events[name] = handler; },
  };
  vm.runInNewContext(script, {
    setTimeout(fn, ms) { timers.set(++id, {fn, ms}); return id; },
    clearTimeout(i) { timers.delete(i); },
    document, require: () => ({ App }),
  });
  await setImmediate();
  return {
    calls, timers, app, html: () => root.innerHTML,
    async click(action) {
      const target = { closest: () => ({ dataset: { action, job: 't1' } }) };
      events.click({ target });
      await setImmediate();
    },
    async tick() {
      const [key, {fn}] = [...timers][0];
      timers.delete(key);
      fn();
      await setImmediate();
    },
    async visible(value) {
      document.hidden = !value;
      events.visibilitychange();
      await setImmediate();
    },
  };
}

test('first ChatGPT result shows a read-only snapshot and seeded charts without another request', async () => {
  const w = await widget(result(true), () => result(true, 110));
  assert.match(w.html(), /模拟/);
  assert.match(w.html(), /只读/);
  assert.match(w.html(), /Train &lt;model&gt;/);
  assert.equal((w.html().match(/class="trace-line"/g) || []).length, 2);
  assert.doesNotMatch(w.html(), /tail-job|stop-job|confirm-stop|SECRET|关机|日志|新建|配对/);
  assert.doesNotMatch(script, /octopus_app_|octopus_exec|data-action="stop-job"|data-action="tail-job"/);
  await w.click('device:1');
  assert.equal((w.html().match(/class="trace-line"/g) || []).length, 1);
  await w.click('stop-job');
  await w.click('tail-job');
  assert.deepEqual(w.calls, []);
  assert.deepEqual([...w.timers.values()].map(x => x.ms), [10000]);
  await w.tick();
  assert.deepEqual(w.calls, [{ name: 'octopus_monitor_refresh', arguments: {} }]);
  assert.equal(w.timers.size, 1);
  assert.equal((w.html().match(/class="trace-line"/g) || []).length, 1);
});

test('wait for tool result, preserve pause through manual refresh and stop at teardown', async () => {
  const w = await widget(null, () => result(false, 110));
  assert.equal(w.timers.size, 0);
  w.app.ontoolresult(result(false));
  await setImmediate();
  assert.match(w.html(), /只读/);
  assert.doesNotMatch(w.html(), /模拟/);
  await w.click('pause-monitor');
  await w.click('refresh-monitor');
  assert.equal(w.calls.length, 1);
  assert.equal(w.timers.size, 0);
  await w.click('pause-monitor');
  await w.visible(false);
  assert.equal(w.timers.size, 0);
  await w.visible(true);
  assert.equal(w.timers.size, 1);
  await w.app.onteardown({});
  await w.visible(false);
  await w.visible(true);
  assert.equal(w.timers.size, 0);
  assert.equal(w.calls.length, 3);
});

test('a broken refresh preserves the previous values and retries without exposing host errors', async () => {
  const w = await widget(result(false), () => ({ isError: true, content: [{text: 'SECRET'}] }));
  await w.tick();
  assert.match(w.html(), /更新失败/);
  assert.match(w.html(), /Train &lt;model&gt;/);
  assert.doesNotMatch(w.html(), /SECRET/);
  assert.deepEqual([...w.timers.values()].map(x => x.ms), [20000]);
});

test('an invalid initial result never starts polling or shows a live label', async () => {
  const w = await widget(result(undefined), () => result(true));
  assert.match(w.html(), /无法获取/);
  assert.doesNotMatch(w.html(), /节点数据|Train/);
  await w.visible(false);
  await w.visible(true);
  assert.equal(w.timers.size, 0);
  assert.equal(w.calls.length, 0);
});

test('switching to demo data during live refresh cannot mix the two histories', async () => {
  const w = await widget(result(false), () => result(true, 110));
  await w.tick();
  assert.match(w.html(), /更新失败/);
  assert.match(w.html(), /节点数据/);
  assert.doesNotMatch(w.html(), /模拟/);
});
