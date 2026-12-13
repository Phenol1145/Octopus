import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

interface DashboardState {
  nodes: any[];
  telemetry: Record<string, any>;
  jobs: any[];
  cost: any;
  catalog: Record<string, any>;
  storage_profiles: any[];
  tunnels: any[];
  slurm_jobs: any[];
  idle_alerts: any[];
  bridge?: { url?: string; port?: number; token?: string; running?: boolean };
}

const state: {
  tab: 'nodes' | 'jobs' | 'cost' | 'storage';
  loading: boolean;
  statusMsg: string;
  showAddNode: boolean;
  logTitle: string;
  logText: string;
  csvReport: string;
  showBridgeToken: boolean;
  estPreset: string;
  estRate: number;
  estCurrency: string;
  estGpus: number;
  estHours: number;
  data: DashboardState;
} = {
  tab: 'nodes',
  loading: false,
  statusMsg: '',
  showAddNode: false,
  logTitle: '',
  logText: '',
  csvReport: '',
  showBridgeToken: false,
  estPreset: 'RTX 4090',
  estRate: 2.4,
  estCurrency: 'CNY',
  estGpus: 1,
  estHours: 4,
  data: {
    nodes: [],
    telemetry: {},
    jobs: [],
    cost: { totals_by_currency: {}, by_node: {}, by_project: {}, sessions: [], budget_alerts: [], active_session_count: 0 },
    catalog: {},
    storage_profiles: [],
    tunnels: [],
    slurm_jobs: [],
    idle_alerts: [],
  },
};

const app = new App({ name: 'Octopus Compute', version: '0.1.0' }, {});
let canMessage = false;
let canContext = false;

function esc(v: unknown): string {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function currencySymbol(cur: string): string {
  return cur?.toUpperCase() === 'USD' ? '$' : '¥';
}

function mergePayload(payload: any) {
  if (!payload || typeof payload !== 'object') return;
  if (Array.isArray(payload.nodes)) state.data.nodes = payload.nodes;
  if (payload.telemetry && typeof payload.telemetry === 'object') {
    state.data.telemetry = { ...state.data.telemetry, ...payload.telemetry };
  }
  if (Array.isArray(payload.jobs)) state.data.jobs = payload.jobs;
  if (payload.cost && typeof payload.cost === 'object') state.data.cost = payload.cost;
  if (payload.catalog && typeof payload.catalog === 'object') state.data.catalog = payload.catalog;
  if (Array.isArray(payload.storage_profiles)) state.data.storage_profiles = payload.storage_profiles;
  if (Array.isArray(payload.tunnels)) state.data.tunnels = payload.tunnels;
  if (Array.isArray(payload.slurm_jobs)) state.data.slurm_jobs = payload.slurm_jobs;
  if (Array.isArray(payload.idle_alerts)) state.data.idle_alerts = payload.idle_alerts;
  if (payload.bridge && typeof payload.bridge === 'object') state.data.bridge = payload.bridge;
}

async function callTool(name: string, args: Record<string, unknown> = {}) {
  state.loading = true;
  state.statusMsg = `Running ${name}...`;
  render();
  try {
    const res: any = await app.callServerTool({ name, arguments: args });
    if (res?.structuredContent) {
      mergePayload(res.structuredContent);
    }
    state.statusMsg = '';
    return res;
  } catch (err: any) {
    state.statusMsg = `Error: ${err?.message || String(err)}`;
    return null;
  } finally {
    state.loading = false;
    render();
  }
}

function renderKpis(): string {
  const nodes = state.data.nodes;
  const tels = Object.values(state.data.telemetry);
  const reachable = tels.filter((t: any) => t?.reachable).length;
  let totalGpus = 0;
  let idleGpus = 0;
  for (const t of tels as any[]) {
    for (const g of t?.gpus || []) {
      totalGpus++;
      if ((g.utilization_gpu_pct ?? 0) <= 5 && (g.memory_used_mib ?? 0) <= 512) idleGpus++;
    }
  }
  const runningJobs = state.data.jobs.filter((j: any) => j.status === 'running').length;
  const totals = state.data.cost?.totals_by_currency || {};
  const curKeys = Object.keys(totals);
  const primaryCur = curKeys[0] || 'CNY';
  const curSummary = totals[primaryCur] || { total_cost: 0, idle_cost: 0, current_burn_rate_per_hour: 0 };
  const sym = currencySymbol(primaryCur);

  return `
    <div class="kpi-grid">
      <div class="kpi">
        <div class="kpi-label">算力节点 (Nodes)</div>
        <div class="kpi-val">${nodes.length} <span style="font-size:12px;font-weight:400;color:var(--text-secondary)">(${reachable} online)</span></div>
        <div class="kpi-sub">${totalGpus} GPUs · ${idleGpus} 空闲</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">活跃后台作业 (Jobs)</div>
        <div class="kpi-val">${runningJobs}</div>
        <div class="kpi-sub">累计记录 ${state.data.jobs.length} 个任务</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">实时燃烧率 (Burn Rate)</div>
        <div class="kpi-val">${sym}${Number(curSummary.current_burn_rate_per_hour || 0).toFixed(2)}/h</div>
        <div class="kpi-sub">${state.data.cost?.active_session_count || 0} 个计费会话进行中</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">累计算力支出 (${esc(primaryCur)})</div>
        <div class="kpi-val">${sym}${Number(curSummary.total_cost || 0).toFixed(2)}</div>
        <div class="kpi-sub">空转损耗 ${sym}${Number(curSummary.idle_cost || 0).toFixed(2)}</div>
      </div>
    </div>
  `;
}

function renderAlerts(): string {
  const budgetAlerts = state.data.cost?.budget_alerts || [];
  const idleAlerts = (state.data.idle_alerts || []).filter((a: any) => a.alert);
  const msgs: string[] = [];
  for (const b of budgetAlerts) {
    msgs.push(`预算预警 [${esc(b.node_id)}]: 已消耗 ${currencySymbol(b.currency)}${Number(b.spent).toFixed(2)} / 限额 ${currencySymbol(b.currency)}${Number(b.budget_limit).toFixed(2)} (${Number(b.pct).toFixed(0)}%)`);
  }
  for (const a of idleAlerts) {
    msgs.push(`空转告警 [${esc(a.node_id)}]: GPU 已连续空闲 ${Number(a.idle_minutes).toFixed(1)} 分钟，请及时停止计费或关机！`);
  }
  if (!msgs.length) return '';
  return `<div class="alert-banner">${msgs.join('<br/>')}</div>`;
}

function renderNodesTab(): string {
  const addForm = state.showAddNode
    ? `
    <div class="card">
      <div class="card-header">
        <div class="card-title">快速注册 SSH / 租赁平台 / Slurm 节点</div>
        <button data-action="toggle-add-node">收起</button>
      </div>
      <div class="form-grid">
        <div style="grid-column: 1 / -1;">
          <label>SSH 连接串 (支持 AutoDL / RunPod / Vast.ai 直连串或 user@host)</label>
          <input id="inp-ssh" placeholder="ssh -p 38122 root@connect.westb.seetacloud.com" />
        </div>
        <div>
          <label>节点 ID (可选)</label>
          <input id="inp-node-id" placeholder="autodl-4090-1" />
        </div>
        <div>
          <label>密码环境变量 (~/.env 中的变量名，免密留空)</label>
          <input id="inp-pass-env" placeholder="OCTOPUS_SSH_PASS_1" />
        </div>
        <div>
          <label>节点角色</label>
          <select id="inp-role">
            <option value="direct">直连算力机 (Direct GPU)</option>
            <option value="slurm_login">Slurm 集群登录节点</option>
          </select>
        </div>
        <div>
          <label>单价 (每小时)</label>
          <input id="inp-rate" type="number" step="0.01" value="2.40" />
        </div>
        <div>
          <label>币种 & 计费维度</label>
          <select id="inp-billing">
            <option value="CNY:per_gpu">CNY ¥ / 每张 GPU·小时</option>
            <option value="CNY:per_instance">CNY ¥ / 整机·小时</option>
            <option value="USD:per_gpu">USD $ / 每张 GPU·小时</option>
            <option value="USD:per_instance">USD $ / 整机·小时</option>
          </select>
        </div>
      </div>
      <div style="margin-top:10px;display:flex;gap:8px;">
        <button class="primary" data-action="submit-add-node">保存节点</button>
        <button data-action="import-ssh-config">从 ~/.ssh/config 自动导入</button>
      </div>
    </div>`
    : `<div style="margin-bottom:10px;display:flex;gap:8px;">
        <button class="primary" data-action="toggle-add-node">+ 添加 SSH 算力节点</button>
        <button data-action="import-ssh-config">导入 ~/.ssh/config</button>
      </div>`;

  if (!state.data.nodes.length) {
    return addForm + `<div class="empty">暂未注册云算力节点。点击上方「+ 添加 SSH 算力节点」粘贴 AutoDL/RunPod/集群 SSH 连接串，或在对话中直接让 Octopus 添加。</div>`;
  }

  const activeNodeIds = new Set(
    (state.data.cost?.sessions || [])
      .filter((s: any) => s.state === 'active')
      .map((s: any) => s.node_id)
  );

  const cards = state.data.nodes
    .map((n: any) => {
      const tel = state.data.telemetry[n.node_id];
      const sym = currencySymbol(n.cost_policy?.currency || 'CNY');
      const rate = Number(n.cost_policy?.hourly_rate || 0).toFixed(2);
      const modeLbl = n.cost_policy?.billing_mode === 'per_gpu' ? '/GPU·h' : '/h';
      const isBilling = activeNodeIds.has(n.node_id);
      const reachBadge = !tel
        ? `<span class="badge">未探测</span>`
        : tel.reachable
        ? `<span class="badge ok">Online · ${Number(tel.latency_ms || 0).toFixed(0)}ms</span>`
        : `<span class="badge err">Offline</span>`;

      const gpuHtml =
        tel?.reachable && Array.isArray(tel.gpus) && tel.gpus.length
          ? tel.gpus
              .map((g: any) => {
                const memPct = g.memory_total_mib > 0 ? Math.min(100, (g.memory_used_mib / g.memory_total_mib) * 100) : 0;
                const utilPct = Math.min(100, Math.max(0, Number(g.utilization_gpu_pct || 0)));
                const isIdle = utilPct <= 5 && g.memory_used_mib <= 512;
                return `
                  <div class="gpu-row">
                    <div class="gpu-meta">
                      <span><strong>GPU ${g.index}</strong> · ${esc(g.name)}</span>
                      <span>${isIdle ? '<span class="badge ok">IDLE</span>' : '<span class="badge warn">BUSY</span>'} ${Number(g.temperature_c || 0).toFixed(0)}°C · ${Number(g.power_draw_w || 0).toFixed(0)}W</span>
                    </div>
                    <div class="bars">
                      <div class="bar-wrap">
                        VRAM ${Number(g.memory_used_mib).toFixed(0)} / ${Number(g.memory_total_mib).toFixed(0)} MiB (${memPct.toFixed(0)}%)
                        <div class="bar-track"><div class="bar-fill ${memPct > 85 ? 'high' : ''}" style="width:${memPct}%"></div></div>
                      </div>
                      <div class="bar-wrap">
                        GPU Util ${utilPct.toFixed(0)}%
                        <div class="bar-track"><div class="bar-fill ${isIdle ? 'idle' : 'high'}" style="width:${utilPct}%"></div></div>
                      </div>
                    </div>
                  </div>
                `;
              })
              .join('')
          : tel && !tel.reachable
          ? `<div style="color:var(--danger);font-size:11.5px;margin-top:4px;">连接失败: ${esc(tel.error || 'unreachable')}</div>`
          : tel?.reachable
          ? `<div style="color:var(--text-secondary);font-size:11.5px;margin-top:4px;">CPU ${tel.cpu_cores} cores · Load ${tel.load_avg_1m} · Free Disk ${Number(tel.disk_free_gib || 0).toFixed(1)} GiB (无 NVIDIA GPU 或登录节点)</div>`
          : '';

      return `
        <div class="card">
          <div class="card-header">
            <div class="card-title">
              <span>${esc(n.node_id)}</span>
              <span class="badge info">${esc(n.provider)}</span>
              ${n.role === 'slurm_login' ? '<span class="badge">Slurm</span>' : ''}
              ${reachBadge}
              <span class="badge ${isBilling ? 'warn' : ''}">${sym}${rate}${modeLbl}${isBilling ? ' · 计费中' : ''}</span>
            </div>
            <div class="actions">
              <button data-action="probe-node" data-node="${esc(n.node_id)}">探测 GPU</button>
              <button data-action="toggle-billing" data-node="${esc(n.node_id)}" data-active="${isBilling ? '1' : '0'}">${isBilling ? '结束计费' : '开始计费'}</button>
              ${canContext ? `<button data-action="attach-node" data-node="${esc(n.node_id)}">附加到对话</button>` : ''}
              ${canMessage ? `<button data-action="ask-run" data-node="${esc(n.node_id)}">调度任务</button>` : ''}
              <button class="danger" data-action="shutdown-node" data-node="${esc(n.node_id)}">关机释放</button>
            </div>
          </div>
          <div style="color:var(--text-secondary);font-size:11.5px;">
            <code>${esc(n.user)}@${esc(n.host)}:${esc(n.port)}</code> · Auth: <code>${esc(n.auth_type)}${n.password_env_var ? ` (${esc(n.password_env_var)})` : ''}</code> · Workdir: <code>${esc(n.workdir)}</code>
          </div>
          ${gpuHtml}
        </div>
      `;
    })
    .join('');

  return addForm + cards;
}

function renderJobsTab(): string {
  const jobs = state.data.jobs;
  const logPanel = state.logText
    ? `<div class="card">
        <div class="card-header">
          <div class="card-title">任务日志: ${esc(state.logTitle)}</div>
          <button data-action="close-log">关闭日志</button>
        </div>
        <pre class="log-box">${esc(state.logText)}</pre>
      </div>`
    : '';

  if (!jobs.length) {
    return logPanel + `<div class="empty">暂无远端后台作业记录。通过 Octopus 启动的 tmux/nohup 防断线训练与多节点并行消融任务会在此实时展示。</div>`;
  }

  const rows = jobs
    .slice()
    .reverse()
    .map((j: any) => {
      const stClass = j.status === 'succeeded' ? 'ok' : j.status === 'running' ? 'info' : j.status === 'failed' ? 'err' : 'warn';
      const gpus = Array.isArray(j.gpu_indices) && j.gpu_indices.length ? `GPU [${j.gpu_indices.join(',')}]` : 'All/CPU';
      return `
        <tr>
          <td><code>${esc(j.job_id)}</code><br/><span style="color:var(--text-secondary);font-size:11px;">${esc(j.name)}</span></td>
          <td>${esc(j.node_id)}<br/><span class="badge">${esc(j.backend)} · ${esc(gpus)}</span></td>
          <td>${esc(j.project)}${j.experiment ? ` / ${esc(j.experiment)}` : ''}</td>
          <td><span class="badge ${stClass}">${esc(j.status)}${j.exit_code !== null && j.exit_code !== undefined ? ` (${j.exit_code})` : ''}</span></td>
          <td>
            <div class="actions">
              <button data-action="refresh-job" data-job="${esc(j.job_id)}">刷新</button>
              <button data-action="tail-job" data-job="${esc(j.job_id)}">日志</button>
              ${j.status === 'running' ? `<button class="danger" data-action="stop-job" data-job="${esc(j.job_id)}">终止</button>` : ''}
            </div>
          </td>
        </tr>
      `;
    })
    .join('');

  return `
    ${logPanel}
    <div class="card">
      <div class="card-header">
        <div class="card-title">防断线后台作业池 (tmux / nohup)</div>
        <button data-action="refresh-all">刷新全部状态</button>
      </div>
      <table>
        <thead><tr><th>Job</th><th>节点 & 卡号</th><th>项目 / 实验</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
}

function renderCostTab(): string {
  const cost = state.data.cost || {};
  const totals = cost.totals_by_currency || {};
  const byProject = cost.by_project || {};
  const byNode = cost.by_node || {};
  const catalog = state.data.catalog || {};
  const presetOptions = Object.keys(catalog)
    .map(
      (k) =>
        `<option value="${esc(k)}" ${k === state.estPreset ? 'selected' : ''}>${esc(k)} (¥${catalog[k]?.cny_per_gpu_hr ?? 0} / $${catalog[k]?.usd_per_gpu_hr ?? 0})</option>`
    )
    .join('');

  const estTotal = state.estRate * state.estGpus * state.estHours;
  const estSym = currencySymbol(state.estCurrency);

  const curCards = Object.keys(totals).length
    ? Object.entries(totals)
        .map(([cur, d]: [string, any]) => {
          const sym = currencySymbol(cur);
          const total = Number(d.total_cost || 0);
          const active = Number(d.active_cost || 0);
          const idle = Number(d.idle_cost || 0);
          const eff = total > 0 ? ((active / total) * 100).toFixed(1) : '100.0';
          return `
            <div class="card">
              <div class="card-header">
                <div class="card-title">币种账单汇总 (${esc(cur)})</div>
                <span class="badge info">有效算力利用率 ${eff}%</span>
              </div>
              <div class="kpi-grid" style="margin:6px 0 0;">
                <div class="kpi"><div class="kpi-label">总支出</div><div class="kpi-val">${sym}${total.toFixed(2)}</div><div class="kpi-sub">${Number(d.total_hours || 0).toFixed(2)} 小时</div></div>
                <div class="kpi"><div class="kpi-label">有效训练支出</div><div class="kpi-val">${sym}${active.toFixed(2)}</div></div>
                <div class="kpi"><div class="kpi-label">空转浪费支出</div><div class="kpi-val" style="color:var(--warn)">${sym}${idle.toFixed(2)}</div><div class="kpi-sub">${Number(d.idle_hours || 0).toFixed(2)} 空闲小时</div></div>
                <div class="kpi"><div class="kpi-label">当前燃烧率</div><div class="kpi-val">${sym}${Number(d.current_burn_rate_per_hour || 0).toFixed(2)}/h</div></div>
              </div>
            </div>
          `;
        })
        .join('')
    : `<div class="empty" style="margin-bottom:10px;">暂无历史计费流水。在节点卡片点击「开始计费」或启动训练任务时自动记账。</div>`;

  const projRows = Object.entries(byProject)
    .map(([proj, d]: [string, any]) => `<tr><td><strong>${esc(proj)}</strong></td><td>${esc(JSON.stringify(d))}</td></tr>`)
    .join('');

  const nodeRows = Object.entries(byNode)
    .map(([nid, d]: [string, any]) => `<tr><td><code>${esc(nid)}</code></td><td>${esc(JSON.stringify(d))}</td></tr>`)
    .join('');

  return `
    ${curCards}
    <div class="card">
      <div class="card-header">
        <div class="card-title">训练前成本预估计算器 (Cost Estimator)</div>
      </div>
      <div class="form-grid">
        <div>
          <label>参考 GPU 型号预设</label>
          <select id="est-preset">${presetOptions || '<option value="RTX 4090">RTX 4090</option>'}</select>
        </div>
        <div>
          <label>单卡每小时费率</label>
          <input id="est-rate" type="number" step="0.01" value="${state.estRate}" />
        </div>
        <div>
          <label>币种</label>
          <select id="est-cur">
            <option value="CNY" ${state.estCurrency === 'CNY' ? 'selected' : ''}>CNY (¥)</option>
            <option value="USD" ${state.estCurrency === 'USD' ? 'selected' : ''}>USD ($)</option>
          </select>
        </div>
        <div>
          <label>并发 GPU 卡数</label>
          <input id="est-gpus" type="number" min="1" value="${state.estGpus}" />
        </div>
        <div>
          <label>预计运行时长 (小时)</label>
          <input id="est-hours" type="number" step="0.5" min="0.5" value="${state.estHours}" />
        </div>
      </div>
      <div style="margin-top:10px;font-weight:600;color:var(--accent);">
        预计总成本：${estSym}${estTotal.toFixed(2)} （共 ${(state.estGpus * state.estHours).toFixed(1)} GPU·Hours）
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div class="card-title">按项目与节点归集明细</div>
        <button class="primary" data-action="export-csv">导出 CSV 账单</button>
      </div>
      ${projRows ? `<table><thead><tr><th>Project</th><th>币种支出明细</th></tr></thead><tbody>${projRows}</tbody></table>` : ''}
      ${nodeRows ? `<table style="margin-top:8px;"><thead><tr><th>Node ID</th><th>币种支出明细</th></tr></thead><tbody>${nodeRows}</tbody></table>` : ''}
      ${state.csvReport ? `<pre class="log-box" style="margin-top:8px;">${esc(state.csvReport)}</pre>` : ''}
    </div>
  `;
}

function renderStorageTab(): string {
  const profiles = state.data.storage_profiles || [];
  const tunnels = state.data.tunnels || [];
  const slurm = state.data.slurm_jobs || [];
  const bridge = state.data.bridge || {};
  const bridgeUrl = bridge.url || 'http://127.0.0.1:27182';
  const bridgeTok = bridge.token || '';
  const maskedTok = bridgeTok ? (state.showBridgeToken ? bridgeTok : `${bridgeTok.slice(0, 6)}••••••••••••••••${bridgeTok.slice(-4)}`) : '(初始化中)';

  const profRows = profiles.length
    ? profiles
        .map(
          (p: any) => `
        <tr>
          <td><strong>${esc(p.profile_id)}</strong></td>
          <td><span class="badge info">${esc(p.kind)}</span></td>
          <td><code>${esc(p.kind === 'webdav' ? p.endpoint_url : p.rclone_remote)}</code></td>
          <td><code>${esc(p.base_path)}</code></td>
        </tr>`
        )
        .join('')
    : `<tr><td colspan="4" style="color:var(--text-secondary);">暂未配置 WebDAV / 网盘 (坚果云 / AList / 阿里云盘 / rclone)。</td></tr>`;

  const tunRows = tunnels.length
    ? tunnels
        .map(
          (t: any) => `
        <tr>
          <td><code>${esc(t.tunnel_id)}</code></td>
          <td>${esc(t.node_id)}</td>
          <td><code>localhost:${esc(t.local_port)} -> ${esc(t.remote_host)}:${esc(t.remote_port)}</code></td>
          <td><span class="badge ${t.alive ? 'ok' : 'err'}">${t.alive ? 'Active' : 'Stopped'}</span></td>
          <td><button class="danger" data-action="stop-tunnel" data-tunnel="${esc(t.tunnel_id)}">断开</button></td>
        </tr>`
        )
        .join('')
    : `<tr><td colspan="5" style="color:var(--text-secondary);">暂无活跃 SSH 本地端口转发隧道 (TensorBoard / Jupyter / vLLM)。</td></tr>`;

  const slurmRows = slurm.length
    ? slurm
        .map(
          (s: any) => `
        <tr>
          <td><code>${esc(s.slurm_id)}</code></td>
          <td>${esc(s.name)}</td>
          <td>${esc(s.partition)}</td>
          <td><span class="badge info">${esc(s.state)}</span></td>
          <td>${esc(s.elapsed)} · ${esc(s.nodelist)}</td>
        </tr>`
        )
        .join('')
    : `<tr><td colspan="5" style="color:var(--text-secondary);">暂无队列中的 Slurm 作业（或尚未探测 Slurm 登录节点）。</td></tr>`;

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>浏览器插件本地桥接 (Browser Extension Bridge)</span>
          <span class="badge ${bridge.running ? 'ok' : 'info'}">${bridge.running ? 'Listening' : 'Ready'}</span>
        </div>
        <div class="actions">
          <button data-action="toggle-bridge-token">${state.showBridgeToken ? '隐藏配对码' : '显示配对码'}</button>
        </div>
      </div>
      <div style="font-size:12px;color:var(--text-secondary);">
        在 Chrome / Edge / Arc 安装 <code>browser-extension/</code> 后，填入以下本机回环地址与配对码，即可在 AutoDL / RunPod / Vast.ai 网页内直接识别并一键导入算力实例：<br/>
        Bridge URL: <code>${esc(bridgeUrl)}</code> &nbsp;·&nbsp; Pairing Token: <code style="user-select:all;">${esc(maskedTok)}</code>
      </div>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">WebDAV & 网盘联动配置 (远端算力机直连拉取数据集 / 回传权重)</div></div>
      <table>
        <thead><tr><th>Profile ID</th><th>类型</th><th>Endpoint / Remote</th><th>默认路径</th></tr></thead>
        <tbody>${profRows}</tbody>
      </table>
      <div class="form-grid" style="margin-top:10px;">
        <div><label>Profile ID</label><input id="st-id" placeholder="jianguoyun / alist" /></div>
        <div>
          <label>类型</label>
          <select id="st-kind">
            <option value="webdav">WebDAV (坚果云/Nextcloud/AList)</option>
            <option value="rclone">rclone 网盘 (阿里云盘/百度/S3/OSS)</option>
          </select>
        </div>
        <div><label>WebDAV URL 或 rclone remote</label><input id="st-url" placeholder="https://dav.jianguoyun.com/dav/ 或 aliyun:" /></div>
        <div><label>用户名 (WebDAV)</label><input id="st-user" placeholder="user@example.com" /></div>
        <div><label>密码环境变量 (~/.env)</label><input id="st-pass-env" placeholder="OCTOPUS_WEBDAV_PASS" /></div>
      </div>
      <div style="margin-top:8px;"><button class="primary" data-action="add-storage">保存存储配置</button></div>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">SSH 本地端口转发隧道 (TensorBoard / Jupyter / API)</div></div>
      <table>
        <thead><tr><th>Tunnel ID</th><th>节点</th><th>映射端口</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>${tunRows}</tbody>
      </table>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">高校 / 实验室 Slurm 作业队列</div></div>
      <table>
        <thead><tr><th>Job ID</th><th>名称</th><th>分区</th><th>状态</th><th>耗时 / 节点</th></tr></thead>
        <tbody>${slurmRows}</tbody>
      </table>
    </div>
  `;
}

function render() {
  const root = document.getElementById('app');
  if (!root) return;

  const tabBody =
    state.tab === 'nodes'
      ? renderNodesTab()
      : state.tab === 'jobs'
      ? renderJobsTab()
      : state.tab === 'cost'
      ? renderCostTab()
      : renderStorageTab();

  root.innerHTML = `
    <div class="topbar">
      <div class="brand">
        <span class="brand-dot"></span>
        <span>Octopus Cloud Compute</span>
        ${state.statusMsg ? `<span class="badge info">${esc(state.statusMsg)}</span>` : ''}
      </div>
      <div class="actions">
        <button class="primary" data-action="probe-fleet" ${state.loading ? 'disabled' : ''}>探测全集群 GPU</button>
        <button data-action="refresh-all" ${state.loading ? 'disabled' : ''}>刷新面板</button>
        ${canContext ? `<button data-action="attach-fleet">附加算力摘要到对话</button>` : ''}
      </div>
    </div>
    ${renderKpis()}
    ${renderAlerts()}
    <div class="tabs">
      <button class="tab ${state.tab === 'nodes' ? 'active' : ''}" data-tab="nodes">算力节点 & GPU (${state.data.nodes.length})</button>
      <button class="tab ${state.tab === 'jobs' ? 'active' : ''}" data-tab="jobs">后台作业 (${state.data.jobs.length})</button>
      <button class="tab ${state.tab === 'cost' ? 'active' : ''}" data-tab="cost">成本核算</button>
      <button class="tab ${state.tab === 'storage' ? 'active' : ''}" data-tab="storage">Slurm / 网盘 / 隧道</button>
    </div>
    <div>${tabBody}</div>
  `;
}

document.addEventListener('click', async (ev) => {
  const target = (ev.target as HTMLElement)?.closest('button');
  if (!target) return;

  const tab = target.getAttribute('data-tab') as any;
  if (tab) {
    state.tab = tab;
    render();
    return;
  }

  const action = target.getAttribute('data-action');
  if (!action) return;

  if (action === 'toggle-add-node') {
    state.showAddNode = !state.showAddNode;
    render();
  } else if (action === 'refresh-all') {
    await callTool('octopus_app_refresh', { probe: false });
  } else if (action === 'probe-fleet') {
    await callTool('octopus_app_refresh', { probe: true });
  } else if (action === 'probe-node') {
    const nodeId = target.getAttribute('data-node') || '';
    await callTool('octopus_app_probe_node', { node_id: nodeId });
  } else if (action === 'import-ssh-config') {
    await callTool('octopus_app_import_ssh_config', {});
  } else if (action === 'submit-add-node') {
    const rawSsh = (document.getElementById('inp-ssh') as HTMLInputElement)?.value?.trim();
    if (!rawSsh) return;
    const nodeId = (document.getElementById('inp-node-id') as HTMLInputElement)?.value?.trim() || undefined;
    const passEnv = (document.getElementById('inp-pass-env') as HTMLInputElement)?.value?.trim() || undefined;
    const role = (document.getElementById('inp-role') as HTMLSelectElement)?.value || 'direct';
    const rate = parseFloat((document.getElementById('inp-rate') as HTMLInputElement)?.value || '0') || 0;
    const [currency, billingMode] = ((document.getElementById('inp-billing') as HTMLSelectElement)?.value || 'CNY:per_gpu').split(':');
    await callTool('octopus_app_add_node', {
      ssh_command: rawSsh,
      node_id: nodeId,
      password_env_var: passEnv,
      role,
      hourly_rate: rate,
      currency,
      billing_mode: billingMode,
    });
    state.showAddNode = false;
    render();
  } else if (action === 'toggle-billing') {
    const nodeId = target.getAttribute('data-node') || '';
    const isActive = target.getAttribute('data-active') === '1';
    await callTool('octopus_app_toggle_billing', { node_id: nodeId, active: !isActive });
  } else if (action === 'shutdown-node') {
    const nodeId = target.getAttribute('data-node') || '';
    await callTool('octopus_app_shutdown_node', { node_id: nodeId });
  } else if (action === 'attach-node' && canContext) {
    const nodeId = target.getAttribute('data-node') || '';
    const node = state.data.nodes.find((n: any) => n.node_id === nodeId);
    const tel = state.data.telemetry[nodeId];
    await app.updateModelContext({
      content: [
        {
          type: 'text',
          text: `Selected Octopus Compute Node: ${JSON.stringify({ node, telemetry: tel })}`,
          _meta: { 'com.google.antigravity/ui': { label: `Octopus Node: ${nodeId}` } },
        } as any,
      ],
    });
    state.statusMsg = `已附加节点 ${nodeId} 到下一条对话消息`;
    render();
  } else if (action === 'attach-fleet' && canContext) {
    await app.updateModelContext({
      content: [
        {
          type: 'text',
          text: `Octopus Fleet Snapshot: ${JSON.stringify({
            nodes: state.data.nodes.map((n: any) => n.node_id),
            telemetry: state.data.telemetry,
            cost_totals: state.data.cost?.totals_by_currency,
          })}`,
          _meta: { 'com.google.antigravity/ui': { label: 'Octopus Fleet & Cost Snapshot' } },
        } as any,
      ],
    });
    state.statusMsg = '已附加集群算力与成本摘要到下一条消息';
    render();
  } else if (action === 'ask-run' && canMessage) {
    const nodeId = target.getAttribute('data-node') || '';
    await app.sendMessage({
      role: 'user',
      content: [{ type: 'text', text: `请探测 Octopus 节点 ${nodeId} 的空闲 GPU 状态，并准备在该节点上同步代码并启动后台训练任务。` }],
    });
  } else if (action === 'refresh-job') {
    const jobId = target.getAttribute('data-job') || '';
    await callTool('octopus_app_job_action', { job_id: jobId, action: 'refresh' });
  } else if (action === 'tail-job') {
    const jobId = target.getAttribute('data-job') || '';
    const res = await callTool('octopus_app_job_action', { job_id: jobId, action: 'tail' });
    if (res?.structuredContent?.log_output !== undefined) {
      state.logTitle = jobId;
      state.logText = res.structuredContent.log_output || '(空日志)';
      render();
    }
  } else if (action === 'stop-job') {
    const jobId = target.getAttribute('data-job') || '';
    await callTool('octopus_app_job_action', { job_id: jobId, action: 'stop' });
  } else if (action === 'close-log') {
    state.logText = '';
    render();
  } else if (action === 'export-csv') {
    const res = await callTool('octopus_app_export_cost', { fmt: 'csv' });
    if (res?.structuredContent?.report) {
      state.csvReport = res.structuredContent.report;
      render();
    }
  } else if (action === 'add-storage') {
    const profileId = (document.getElementById('st-id') as HTMLInputElement)?.value?.trim();
    if (!profileId) return;
    const kind = (document.getElementById('st-kind') as HTMLSelectElement)?.value || 'webdav';
    const urlOrRemote = (document.getElementById('st-url') as HTMLInputElement)?.value?.trim() || '';
    const username = (document.getElementById('st-user') as HTMLInputElement)?.value?.trim() || '';
    const passEnv = (document.getElementById('st-pass-env') as HTMLInputElement)?.value?.trim() || undefined;
    await callTool('octopus_app_add_storage', {
      profile_id: profileId,
      kind,
      endpoint_url: kind === 'webdav' ? urlOrRemote : '',
      rclone_remote: kind === 'rclone' ? urlOrRemote : '',
      username,
      password_env_var: passEnv,
    });
  } else if (action === 'stop-tunnel') {
    const tunnelId = target.getAttribute('data-tunnel') || '';
    await callTool('octopus_app_stop_tunnel', { tunnel_id: tunnelId });
  } else if (action === 'toggle-bridge-token') {
    state.showBridgeToken = !state.showBridgeToken;
    render();
  }
});

document.addEventListener('change', (ev) => {
  const el = ev.target as HTMLElement;
  if (!el) return;
  if (el.id === 'est-preset') {
    const val = (el as HTMLSelectElement).value;
    state.estPreset = val;
    const entry = state.data.catalog?.[val];
    if (entry) {
      state.estRate = state.estCurrency === 'USD' ? Number(entry.usd_per_gpu_hr || 0) : Number(entry.cny_per_gpu_hr || 0);
    }
    render();
  } else if (el.id === 'est-rate') {
    state.estRate = parseFloat((el as HTMLInputElement).value || '0') || 0;
    render();
  } else if (el.id === 'est-cur') {
    state.estCurrency = (el as HTMLSelectElement).value;
    const entry = state.data.catalog?.[state.estPreset];
    if (entry) {
      state.estRate = state.estCurrency === 'USD' ? Number(entry.usd_per_gpu_hr || 0) : Number(entry.cny_per_gpu_hr || 0);
    }
    render();
  } else if (el.id === 'est-gpus') {
    state.estGpus = Math.max(1, parseInt((el as HTMLInputElement).value || '1', 10) || 1);
    render();
  } else if (el.id === 'est-hours') {
    state.estHours = Math.max(0.1, parseFloat((el as HTMLInputElement).value || '1') || 1);
    render();
  }
});

// Register MCP App lifecycle handlers BEFORE connect()
app.ontoolinput = () => {
  state.loading = true;
  render();
};

app.ontoolresult = (result: any) => {
  state.loading = false;
  if (result?.structuredContent) {
    mergePayload(result.structuredContent);
  }
  render();
};

app.onhostcontextchanged = (ctx: any) => {
  if (ctx?.theme) {
    applyDocumentTheme(ctx.theme);
    document.documentElement.setAttribute('data-theme', ctx.theme);
  }
  if (ctx?.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
};

async function boot() {
  render();
  try {
    await app.connect();
    const caps: any = app.getHostCapabilities() || {};
    canMessage = Boolean(caps.message);
    canContext = Boolean(caps.updateModelContext);
    const ctx: any = app.getHostContext();
    if (ctx?.theme) {
      applyDocumentTheme(ctx.theme);
      document.documentElement.setAttribute('data-theme', ctx.theme);
    }
    if (ctx?.styles?.variables) {
      applyHostStyleVariables(ctx.styles.variables);
    }
    render();
    // Eagerly fetch initial snapshot when opened via aux_pane "+" or global sidebar
    if (!state.data.nodes.length && !Object.keys(state.data.catalog).length) {
      await callTool('octopus_app_refresh', { probe: false });
    }
  } catch {
    render();
  }
}

boot();
