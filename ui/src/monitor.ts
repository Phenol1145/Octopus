import { MetricBuffer, renderMetrics } from './metrics';

/** Poll only while the monitor is visible. Never let an old response overwrite a new action. */
export class JobFeed {
  metrics = new MetricBuffer();
  paused = false;
  failed = false;
  checkedAt = 0;
  unavailable = new Set<string>();
  logId = '';
  logText = '';
  logError = false;
  confirmStop = '';
  showHistory = false;
  private timer?: ReturnType<typeof setTimeout>;
  private version = 0;
  private pending = false;
  private queued = false;

  constructor(
    private visible: () => boolean,
    private request: (logId: string) => Promise<any>,
    private publish: (jobs?: Job[]) => void,
  ) {}

  invalidate() {
    clearTimeout(this.timer);
    this.queued = false;
    this.version++;
  }

  refresh(manual = false) {
    this.invalidate();
    if (!this.visible() || (this.paused && !manual)) return;
    if (this.pending) {
      this.queued = true;
      return;
    }
    void this.read(this.version);
  }

  private async read(version: number) {
    this.pending = true;
    let jobs;
    try {
      const data = await this.request(this.logId);
      if (!Array.isArray(data?.jobs)) throw new Error('Missing job list');
      if (version !== this.version || !this.visible()) return;
      this.metrics.record(data);
      jobs = data.jobs;
      this.failed = false;
      this.checkedAt = Number(data.checked_at) || Date.now() / 1000;
      this.unavailable = new Set(data.unavailable_job_ids || []);
      if (this.logId && data.log_job_id === this.logId) {
        this.logError = Boolean(data.log_error);
        if (!this.logError) this.logText = data.log_output || '还没有日志输出';
      }
    } catch {
      if (version === this.version) this.failed = true;
    } finally {
      this.pending = false;
      if (this.queued) {
        this.refresh(true);
      } else if (version === this.version && this.visible()) {
        this.publish(jobs);
        if (!this.paused) this.timer = setTimeout(() => this.refresh(), this.failed ? 20000 : 10000);
      }
    }
  }
}

export interface Job {
  job_id: string;
  name: string;
  node_id: string;
  status: string;
  gpu_indices: number[];
  started_at: number;
  finished_at?: number;
  exit_code?: number;
  backend: string;
  project: string;
  experiment: string;
  auto_shutdown: boolean;
}

export function icon(name: string) {
  const paths: Record<string, string> = {
    pulse: 'M2 12h5l3-8 4 16 3-8h5',
    clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2',
    terminal: 'M4 6l6 6-6 6m8 0h8',
    node: 'M3 4h18v6H3zM3 14h18v6H3zM6 7h1m-1 10h1',
    refresh: 'M20 10a8 8 0 1 0-.7 6M20 4v6h-6',
    pause: 'M8 5v14M16 5v14',
    play: 'M7 4l12 8-12 8z',
    plus: 'M5 12h14M12 5v14',
    back: 'M20 12H4m7-7-7 7 7 7',
  };
  return `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
}

function clock(seconds: number) {
  return new Date(seconds * 1000).toLocaleTimeString('zh-CN', {hour12: false});
}

function duration(seconds: number) {
  const s = Math.max(0, Math.floor(seconds));
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60].map(x => String(x).padStart(2, '0')).join(':');
}

export function renderMonitor(jobs: Job[], feed: JobFeed, esc: (x: unknown) => string) {
  return renderMonitorBody(jobs, feed, esc, (j, running) => {
    const id = esc(j.job_id);
    const open = feed.logId === j.job_id;
    const context = [j.project !== 'default' && j.project, j.experiment].filter(Boolean).join(' / ');
    return `
      <div class="task-line task-footer">
        <span class="task-project">${esc(context || j.job_id)}${j.auto_shutdown && running ? ' · 完成后请求关机' : ''}</span>
        <button class="ghost" data-action="tail-job" data-job="${id}" aria-expanded="${open}">${icon('terminal')}${open ? '收起日志' : '日志'}</button>
        ${running ? `<button class="ghost stop" data-action="stop-job" data-job="${id}">终止</button>` : ''}
      </div>
      ${feed.confirmStop === j.job_id && running ? `<div class="stop-confirm">终止此任务？
        <button data-action="cancel-stop">取消</button>
        <button data-action="confirm-stop" data-job="${id}" class="danger">确认终止</button></div>` : ''}
      ${open ? `<div class="log-pane"><div>${id} · ${esc(j.backend)} · 最近 80 行${feed.logError ? ' · 读取失败' : ''}</div>
        <pre id="task-log" tabindex="0" class="log-box">${esc(feed.logText || (feed.logError ? '日志暂不可用' : '正在读取日志…'))}</pre></div>` : ''}`;
  });
}

/** Keep management controls in the local dashboard bundle only. */
export function renderMonitorBody(
  jobs: Job[], feed: JobFeed, esc: (x: unknown) => string,
  controls?: (job: Job, running: boolean) => string,
) {
  const statusOf = (job: Job) => feed.unavailable.has(job.job_id) ? 'unknown' : job.status;
  const isActive = (j: Job) => ['running', 'unknown'].includes(statusOf(j));
  const active = jobs.filter(isActive).sort((a,b) => b.started_at-a.started_at);
  const history = jobs.filter(j => !isActive(j)).sort((a,b) => (b.finished_at || b.started_at)-(a.finished_at || a.started_at));
  const names: Record<string, string> = { running:'运行中', failed:'失败', succeeded:'已完成', stopped:'已停止', unknown:'状态未知' };
  const row = (j: Job) => {
    const id = esc(j.job_id);
    const status = statusOf(j);
    const running = status === 'running';
    const offline = status === 'unknown';
    const end = j.finished_at || (running && feed.checkedAt);
    const elapsed = end && j.started_at ? duration(end - j.started_at) : '—';
    const gpu = j.gpu_indices?.length ? 'GPU ' + j.gpu_indices.join(', ') : '未指定 GPU';
    const exit = status === 'failed' && j.exit_code != null ? ' · ' + esc(j.exit_code) : '';
    return `<article class="task-row ${esc(status)}" data-id="${id}">
      <div class="task-line">
        <strong title="${esc(j.name || j.job_id)}">${esc(j.name || j.job_id)}</strong>
        <span class="task-status"><i></i>${esc(names[status] || status)}${exit}</span>
      </div>
      <div class="task-info">
        <span>${icon('node')}${esc(j.node_id)}</span><span>${esc(gpu)}</span>
        <span class="duration" title="运行时长">${icon('clock')}${elapsed}</span>
      </div>
      ${offline ? '<p class="task-note">暂时无法确认任务状态，将在下次更新时重试。</p>' : ''}
      ${isActive(j) ? renderMetrics(j, feed.metrics, esc) : ''}
      ${controls?.(j, running) || ''}
    </article>`;
  };
  const stamp = feed.checkedAt ? clock(feed.checkedAt) : '';
  const note = feed.paused ? '已暂停' : feed.failed ? '更新失败 · 20 秒后重试' : stamp ? '每 10 秒更新' : '正在同步';
  return `<main class="monitor">
    <div class="monitor-heading">
      <h1>任务监控</h1>
      <div class="monitor-tools">
        <button data-action="pause-monitor" class="ghost">${icon(feed.paused ? 'play' : 'pause')}${feed.paused ? '继续' : '暂停'}</button>
        <button data-action="refresh-monitor" class="ghost" title="立即更新" aria-label="立即更新">${icon('refresh')}</button>
      </div>
    </div>
    <div class="feed-note ${feed.failed ? 'error' : feed.paused ? 'paused' : ''}" role="status">
      <i></i>${note}${stamp ? ' · 最近同步 ' + stamp : ''}
    </div>
    <h2>当前任务 <span>${active.length}</span></h2>
    ${active.length ? active.map(row).join('') : `<div class="task-empty">${icon('pulse')}
        ${feed.failed ? '暂时无法获取任务' : feed.checkedAt ? '目前没有运行中的后台任务' : '正在读取任务状态…'}</div>`}
    ${history.length ? `<h2>最近结束 <span>${history.length}</span></h2>
      ${history.slice(0,feed.showHistory ? undefined : 3).map(row).join('')}
      ${history.length > 3 ? `<button class="show-history" data-action="show-history">${feed.showHistory ? '收起历史' : '查看全部 ' + history.length + ' 条记录'}</button>` : ''}` : ''}
  </main>`;
}
