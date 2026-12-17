/** Only numeric samples are kept in memory. Logs and commands are not part of chart history. */
type Reading = number | null | undefined;
interface Device {
  index: number;
  uuid?: string | null;
  name?: string | null;
  utilization_gpu_pct?: Reading;
  memory_used_mib?: Reading;
  memory_total_mib?: Reading;
}
interface Training {
  loss?: Reading;
  step?: Reading;
  total_steps?: Reading;
  epoch?: Reading;
  total_epochs?: Reading;
  progress_pct?: Reading;
}
interface Cost { amount: number; currency: string; scope: 'node' | 'job' | 'estimate' }
interface Metrics { gpus: Device[]; training: Training; cost: Cost | null }
interface Frame { checked_at: number; metrics?: Record<string, Metrics> }
interface Sample { at: number; data: Metrics }
interface JobRef { job_id: string; started_at: number; node_id: string; gpu_indices: number[]; status: string }
interface History {
  samples: Sample[];
  plot: Plot;
  isolate?: number;
}
const labels = { utilization: '利用率', memory: '显存', loss: 'Loss', cost: '费用' };
type Plot = keyof typeof labels;
const numeric = (value: Reading): value is number => typeof value === 'number' && Number.isFinite(value);
const empty: Metrics = { gpus: [], training: {}, cost: null };
const decimal = (value: number) => String(Number(value.toPrecision(5)));
const time = (sec: number) => new Date(sec * 1000).toLocaleTimeString('zh-CN', {hour12: false});
const fmt = (value: number) => value.toLocaleString('en-US', {maximumFractionDigits: 3});
const currency = (code: string) => code === 'CNY' ? '¥' : code === 'USD' ? '$' : code + ' ';
const color = (index: number) => index < 8 ? `var(--gpu-${index})` : `hsl(${index * 137 % 360} 62% 50%)`;

/** A single panel owns its samples and choices. Reopening a panel starts a new history. */
export class MetricBuffer {
  private jobs = new Map<string, History>();
  record(data: Frame & { jobs: JobRef[]; metric_history?: Frame[] }) {
    const active = new Set(data.jobs.filter(j => j.status === 'running' || j.status === 'unknown').map(j => j.job_id));
    for (const key of this.jobs.keys()) if (!active.has(key)) this.jobs.delete(key);
    for (const key of active) {
      const history = this.jobs.get(key) || { samples: [], plot: 'utilization' } as History;
      const points = history.samples;
      const add = (frame: Frame) => {
        if (!numeric(frame.checked_at) || frame.checked_at > data.checked_at || frame.checked_at < data.checked_at - 600) return;
        const last = points.at(-1);
        if (last && frame.checked_at < last.at) return;
        if (last?.at === frame.checked_at) points.pop();
        points.push({at: frame.checked_at, data: frame.metrics?.[key] || empty});
      };
      if (!points.length && Array.isArray(data.metric_history)) data.metric_history.slice(-120).forEach(add);
      add(data);
      while (points.length > 120 || (points.length && points[0].at < data.checked_at - 600)) points.shift();
      this.jobs.set(key, history);
    }
  }

  get(id: string) { return this.jobs.get(id); }

  choose(id: string, action: string) {
    const h = this.jobs.get(id);
    if (!h) return;
    const [kind, value] = action.split(':');
    if (kind === 'plot' && Object.hasOwn(labels, value)) h.plot = value as Plot;
    if (kind === 'device' && /^\d+$/.test(value)) {
      if (h.plot === 'loss' || h.plot === 'cost') h.plot = 'utilization';
      h.isolate = h.isolate === Number(value) ? undefined : Number(value);
    }
    if (kind === 'devices-all') h.isolate = undefined;
  }
}

function deviceRows(job: JobRef, gpus: Device[]) {
  const cards = job.gpu_indices?.length
    ? job.gpu_indices.map(index => gpus.find(g => g.index === index) || {index} as Device)
    : [...gpus];
  return cards.filter(g => Number.isSafeInteger(g.index) && g.index >= 0).sort((a,b) => a.index - b.index);
}

interface Trace {
  title: string;
  color: string;
  values: Reading[];
}

function getTraces(history: History, cards: Device[]): Trace[] {
  const { plot, samples, isolate } = history;
  if (plot === 'loss') {
    return [{title: 'Loss', color:'var(--gpu-1)', values: samples.map(s => s.data.training?.loss)}];
  }
  if (plot === 'cost') {
    const cost = samples.at(-1)?.data.cost;
    return [{title: '费用', color:'var(--gpu-3)', values: samples.map(({data}) =>
      data.cost && data.cost.currency === cost?.currency && data.cost.scope === cost.scope ? data.cost.amount : null)}];
  }
  return cards.filter(g => isolate == null || g.index === isolate).map(g => {
    const lastId = g.uuid || samples.slice().reverse()
      .map(s => s.data.gpus?.find(card => card.index === g.index)?.uuid).find(Boolean);
    return {
      title: 'GPU ' + g.index, color: color(g.index),
      values: samples.map(({data}) => {
        const card = data.gpus?.find(d => d.index === g.index && (!lastId || d.uuid === lastId));
        if (plot === 'utilization') return card?.utilization_gpu_pct;
        return numeric(card?.memory_used_mib) ? card.memory_used_mib / 1024 : null;
      }),
    };
  });
}

/** Draw disjoint paths when an observation is missing or polling was interrupted. */
function chart(history: History, cards: Device[], esc: (s: unknown) => string) {
  const {samples, plot} = history;
  const lines = getTraces(history, cards);
  const values = lines.flatMap(line => line.values.filter(numeric));
  const first = samples[0].at;
  const last = samples.at(-1)!;
  const captions = {utilization: 'GPU 利用率曲线', memory:'显存占用曲线', loss:'Loss 曲线', cost:'费用曲线'};
  if (!values.length) return `<div class="plot-empty">${plot === 'loss' ? '最近的训练日志中没有可识别的 Loss' :
    plot === 'cost' ? '暂无可归属的记账记录或费率' : '暂时没有可用的 GPU 读数'}</div>`;
  if (samples.length < 2) return '<div class="plot-empty">已收到首个采样，等待下一次更新</div>';

  let low = Math.min(...values);
  let high = Math.max(...values);
  let unit = '';
  if (plot === 'utilization') {
    low = 0; high = 100; unit = '%';
  } else if (plot === 'memory') {
    low = 0;
    high = Math.ceil(Math.max(1, high, ...cards.map(g => (g.memory_total_mib || 0) / 1024)));
    unit = ' GiB';
  } else {
    const pad = (high - low || Math.abs(high) || 1) * 0.1;
    low = low >= 0 ? Math.max(0, low - pad) : low - pad;
    high += pad;
    if (plot === 'cost') unit = ' ' + (last.data.cost?.currency || '');
  }
  const x = (sample: Sample) => (sample.at - first) / (last.at - first) * 320;
  const y = (value: number) => (high - value) / (high - low) * 100;
  const paths = lines.map(line => {
    let d = '';
    let dots = '';
    line.values.forEach((value, i) => {
      if (!numeric(value)) return;
      const joined = numeric(line.values[i-1]) && samples[i].at - samples[i-1].at <= 35;
      const px = x(samples[i]).toFixed(2), py = y(value).toFixed(2);
      d += `${joined ? 'L' : 'M'}${px} ${py}`;
      const joinsNext = numeric(line.values[i+1]) && samples[i+1].at - samples[i].at <= 35;
      if (i === samples.length - 1 || (!joined && !joinsNext)) {
        dots += `<circle cx="${px}" cy="${py}" r="2.5" fill="currentColor"/>`;
      }
    });
    return d ? `<g style="color:${line.color}"><title>${line.title}</title><path class="trace-line" d="${d}"/>${dots}</g>` : '';
  }).join('');
  const tick = (n: number) => esc(decimal(n)) + esc(unit);
  const scale = [high, (high + low) / 2, low].map(n => `<span>${tick(n)}</span>`).join('');
  const tips = samples.map((sample, i) => ({
    at: sample.at,
    x: x(sample) / 3.2,
    text: [time(sample.at), ...lines.map(line => {
      const v = line.values[i];
      return line.title + '   ' + (numeric(v) ? decimal(v) + unit : '—');
    })].join('\n'),
  }));
  return `<div class="time-chart">
    <div class="axis-y">${scale}</div>
    <div class="plot-area" data-tips="${esc(JSON.stringify(tips))}" tabindex="0" role="slider"
      aria-label="${captions[plot]}，用左右键查看采样" aria-valuemin="0" aria-valuemax="${samples.length-1}"
      aria-valuenow="${samples.length-1}" aria-valuetext="${esc(tips.at(-1)!.text)}">
      <svg viewBox="0 0 320 100" preserveAspectRatio="none" aria-hidden="true">${paths}</svg>
      <div class="plot-cursor" hidden><output></output></div>
      <div class="axis-x"><span>${time(first)}</span><span>${time(last.at)}</span></div>
    </div>
  </div>`;
}

interface Tip { at: number; x: number; text: string }

function showTip(area: HTMLElement, tips: Tip[], index: number) {
  const cursor = area.querySelector<HTMLElement>('.plot-cursor')!;
  const idx = Math.max(0, Math.min(tips.length - 1, index));
  const tip = tips[idx];
  area.setAttribute('aria-valuenow', String(idx));
  area.setAttribute('aria-valuetext', tip.text);
  cursor.dataset.at = String(tip.at);
  cursor.style.left = tip.x + '%';
  cursor.classList.toggle('on-right', tip.x > 50);
  cursor.querySelector('output')!.textContent = tip.text;
  cursor.hidden = false;
}

/** Keep the keyboard at the same observation while the live window advances. */
export function rememberChart(previous: Element | null) {
  if (!previous?.classList.contains('plot-area')) return;
  const id = previous.closest<HTMLElement>('.task-row')?.dataset.id;
  const at = previous.querySelector<HTMLElement>('.plot-cursor:not([hidden])')?.dataset.at;
  return {id, at};
}

export function restoreChart(root: HTMLElement, position: NonNullable<ReturnType<typeof rememberChart>>) {
  const {id, at} = position;
  const area = Array.from(root.querySelectorAll<HTMLElement>('.plot-area'))
    .find(a => a.closest<HTMLElement>('.task-row')?.dataset.id === id);
  if (!area) return;
  area.focus({preventScroll: true});
  if (!at) return;
  const tips: Tip[] = JSON.parse(area.dataset.tips!);
  const i = tips.findIndex(t => t.at === Number(at));
  if (i >= 0) showTip(area, tips, i);
}

export function inspectChart(event: PointerEvent | KeyboardEvent | FocusEvent) {
  const area = (event.target as Element)?.closest?.<HTMLElement>('.plot-area');
  if (!area) return;
  const cursor = area.querySelector<HTMLElement>('.plot-cursor')!;
  if (event.type === 'pointerout' || event.type === 'focusout' || ('key' in event && event.key === 'Escape')) {
    cursor.hidden = true;
    return;
  }
  const tips: Tip[] = JSON.parse(area.dataset.tips!);
  let idx = Number(area.getAttribute('aria-valuenow'));
  if ('key' in event) {
    if (event.key === 'ArrowLeft') idx--;
    else if (event.key === 'ArrowRight') idx++;
    else if (event.key === 'Home') idx = 0;
    else if (event.key === 'End') idx = tips.length-1;
    else return;
    event.preventDefault();
  } else if ('clientX' in event) {
    const rect = area.getBoundingClientRect();
    const x = (event.clientX - rect.left) / rect.width * 100;
    idx = tips.reduce((best, tip, i) => Math.abs(tip.x - x) < Math.abs(tips[best].x - x) ? i : best, 0);
  }
  showTip(area, tips, idx);
}

function trainingStrip(t: Training, cost: Cost | null, esc: (value: unknown) => string) {
  const progress = numeric(t.progress_pct) && t.progress_pct >= 0 && t.progress_pct <= 100 ? t.progress_pct : null;
  const count = (n: number, total: Reading) => fmt(n) + (numeric(total) ? ' / ' + fmt(total) : '');
  const steps = numeric(t.step) ? count(t.step, t.total_steps) + ' 步' : '';
  const epochs = numeric(t.epoch) ? 'Epoch ' + count(t.epoch, t.total_epochs) : '';
  const current = progress != null ? Number(progress.toFixed(1)) + '%' : steps || epochs || '—';
  const money = cost && numeric(cost.amount) ? esc(currency(cost.currency)) + fmtMoney(cost.amount) : '—';
  const scope = cost?.scope === 'node' ? '节点同期费用' : cost?.scope === 'estimate' ? '预估费用' : '累计费用';
  const details = [steps, epochs].filter(s => s && s !== current).join(' · ');
  return `<div class="metric-strip">
      <div><span>训练进度</span><b>${current}</b></div>
      <div><span>最新 Loss</span><b>${numeric(t.loss) ? decimal(t.loss) : '—'}</b></div>
      <div><span>${scope}</span><b>${money}</b></div>
    </div>
    ${progress == null ? '' : `<progress value="${progress}" max="100" aria-label="训练进度"></progress>`}
    ${details ? `<div class="training-detail">${details}</div>` : ''}`;
}

function fmtMoney(value: number) {
  return value.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}

export function renderMetrics(job: JobRef, buffer: MetricBuffer, esc: (s: unknown) => string) {
  const history = buffer.get(job.job_id);
  if (!history?.samples.length) return '';
  const latest = history.samples.at(-1)!.data;
  let cards = deviceRows(job, latest.gpus || []);
  if (!cards.length && !job.gpu_indices?.length) {
    const prior = history.samples.slice().reverse().find(s => s.data.gpus?.length);
    // Keep the last known identities for the graph, never the stale measurements.
    cards = deviceRows(job, prior?.data.gpus || []).map(({index, name, uuid}) => ({index, name, uuid}));
  }
  const filtered = history.isolate != null && cards.some(g => g.index === history.isolate);
  const current = filtered ? history : {...history, isolate: undefined};
  const id = esc(job.job_id);
  const byGPU = current.plot === 'utilization' || current.plot === 'memory';
  const isolated = filtered && byGPU;
  const options = Object.entries(labels).map(([key,label]) =>
    `<button data-action="plot:${key}" data-job="${id}" aria-pressed="${key === history.plot}">${label}</button>`).join('');
  const models = [...new Set(cards.map(c => c.name).filter(Boolean))];
  const devices = cards.map(g => {
    const used = numeric(g.memory_used_mib) ? g.memory_used_mib / 1024 : null;
    const total = numeric(g.memory_total_mib) && g.memory_total_mib > 0 ? g.memory_total_mib / 1024 : null;
    const memory = used == null ? '—' : used.toFixed(1) + (total ? ' / ' + fmt(total) : '');
    const util = numeric(g.utilization_gpu_pct) ? g.utilization_gpu_pct : null;
    const bar = (amount: number | null) => amount == null ? '' :
      `<span class="meter"><i style="width:${Math.min(100,Math.max(0,amount))}%"></i></span>`;
    const focus = isolated && g.index === current.isolate;
    return `<button class="device-row" data-action="device:${g.index}" data-job="${id}" aria-pressed="${focus}"
      title="${esc(g.name || 'GPU')} · ${focus ? '恢复全部' : '单独查看'}" style="--trace:${color(g.index)}">
      <span class="device-name"><i></i>GPU ${g.index}</span>
      <span>${util == null ? '—' : fmt(util) + '%'}${bar(util)}</span>
      <span>${memory}${bar(total && used != null ? used / total * 100 : null)}</span>
    </button>`;
  }).join('');
  return `<section class="job-metrics">
    ${trainingStrip(latest.training || {}, latest.cost, esc)}
    <div class="metric-detail">
      <div class="trace">
        <div class="plot-tabs">${options}</div>
        ${chart(current, cards, esc)}
      </div>
      <div class="devices">
        <div class="devices-title">
          <span>${esc(models.join(' · ') || 'GPU')} ${cards.length > 1 && models.length === 1 ? ' × ' + cards.length : ''}</span>
          ${isolated ? `<button class="reset-device" data-action="devices-all" data-job="${id}">显示全部</button>` : ''}
        </div>
        ${cards.length ? `<div class="device-labels"><span>设备</span><span>利用率</span><span>显存 · GiB</span></div>
          ${devices}
          <div class="device-scope">${job.gpu_indices?.length ? '整卡读数' : '未指定 GPU，显示节点全部卡'}${cards.length > 1 ? ' · 点选一行单独看曲线' : ''}</div>`
        : '<div class="device-scope">暂无 GPU 读数</div>'}
      </div>
    </div>
  </section>`;
}
