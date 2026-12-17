import {
  App, applyDocumentTheme, applyHostStyleVariables, type McpUiHostContext,
} from '@modelcontextprotocol/ext-apps';
import { JobFeed, renderMonitorBody, type Job } from './monitor';
import { inspectChart, rememberChart, restoreChart } from './metrics';

const root = document.getElementById('app')!;
const app = new App({ name: 'Octopus Monitor', version: '0.2.0' }, {});
let connected = false;
let closed = false;
let demo: boolean | undefined;
let initial: Record<string, unknown> | undefined;
let jobs: Job[] = [];

function esc(value: unknown) {
  return String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function isSnapshot(data: unknown): data is Record<string, unknown> & { demo: boolean } {
  return !!data && typeof data === 'object' &&
    'jobs' in data && Array.isArray(data.jobs) &&
    'demo' in data && typeof data.demo === 'boolean' &&
    'checked_at' in data && Number.isFinite(data.checked_at);
}

function render() {
  const focused = document.activeElement;
  const action = focused?.getAttribute('data-action');
  const job = focused?.getAttribute('data-job');
  const chart = rememberChart(focused);
  root.innerHTML = `<header class="topbar"><strong class="brand">Octopus</strong>
    <span class="task-status">${demo ? '模拟数据' : '节点数据'} · 只读</span></header>` +
    renderMonitorBody(jobs, feed, esc);
  if (action) {
    Array.from(root.querySelectorAll('button')).find(button =>
      button.dataset.action === action && button.getAttribute('data-job') === job
    )?.focus({ preventScroll: true });
  } else if (chart) restoreChart(root, chart);
}

const feed = new JobFeed(
  () => connected && !closed && !document.hidden && demo !== undefined,
  async () => {
    // Feed the opening tool result into the same polling loop without a second request.
    if (initial) {
      const snapshot = initial;
      initial = undefined;
      return snapshot;
    }
    const result = await app.callServerTool({ name: 'octopus_monitor_refresh', arguments: {} });
    const data = result.structuredContent;
    if (result.isError || !isSnapshot(data) || data.demo !== demo) throw new Error('Refresh failed');
    return data;
  },
  updated => {
    if (updated) jobs = updated;
    render();
  },
);

function unavailable() {
  feed.invalidate();
  demo = undefined;
  initial = undefined;
  root.innerHTML = '<div role="alert" class="notice error">无法获取 Octopus 只读监控数据，请重新打开面板。</div>';
}

function setTheme(ctx?: McpUiHostContext) {
  if (ctx?.theme) {
    applyDocumentTheme(ctx.theme);
    document.documentElement.setAttribute('data-theme', ctx.theme);
  }
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
}

app.onhostcontextchanged = setTheme;
app.ontoolresult = result => {
  if (closed) return;
  const data = result.structuredContent;
  if (result.isError || !isSnapshot(data)) return unavailable();
  demo = data.demo;
  initial = { ...data, metric_history: result._meta?.metric_history ?? data.metric_history };
  if (connected) feed.refresh(true);
};
app.ontoolcancelled = unavailable;
app.onteardown = async () => {
  closed = true;
  feed.invalidate();
  return {};
};

document.addEventListener('visibilitychange', () => feed.refresh());
for (const event of ['pointermove', 'pointerdown', 'pointerout', 'focusout', 'keydown'] as const) {
  document.addEventListener(event, inspectChart);
}
document.addEventListener('click', event => {
  const button = (event.target as Element)?.closest<HTMLButtonElement>('button');
  const action = button?.dataset.action;
  if (!button || !action || closed || demo === undefined) return;
  if (action === 'refresh-monitor') return feed.refresh(true);
  if (action === 'pause-monitor') {
    feed.paused = !feed.paused;
    feed.refresh();
  } else if (action === 'show-history') {
    feed.showHistory = !feed.showHistory;
  } else if (action.startsWith('plot:') || action.startsWith('device:') || action === 'devices-all') {
    feed.metrics.choose(button.dataset.job || '', action);
  } else return;
  render();
});

root.innerHTML = '<div class="task-empty" role="status">正在读取 Octopus 任务状态…</div>';
app.connect().then(() => {
  connected = true;
  setTheme(app.getHostContext());
  if (initial) feed.refresh(true);
}).catch(unavailable);
