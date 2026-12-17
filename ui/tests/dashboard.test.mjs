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
    document, require: () => ({ App }), console,
    navigator: { clipboard: { writeText: async value => copied.push(value) } },
  });
  await setImmediate();
  const click = attrs => events.click({ target: { closest: () => ({ getAttribute: key => attrs[key] }) } });
  return {
    html: () => root.innerHTML, copied,
    tab: name => click({ 'data-tab': name }),
    action: name => click({ 'data-action': name, 'data-node': 'gpu1' }),
  };
}

test('manual shutdown reports command outcome without claiming provider billing stopped', async () => {
  let fail = true;
  const ui = await dashboard(({ name }) => {
    const snapshot = {
      nodes: [{ node_id: 'gpu1', provider: 'custom' }],
      cost: { sessions: fail ? [{ state: 'active', node_id: 'gpu1' }] : [] },
    };
    if (name === 'octopus_app_refresh') return { structuredContent: snapshot };
    assert.equal(name, 'octopus_app_shutdown_node');
    return {
      isError: fail, structuredContent: snapshot,
      content: [{ type: 'text', text: fail ? '关机未确认' : '请在云平台核对费用' }],
    };
  });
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
