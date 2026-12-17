import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

import { JobFeed, renderMonitor, icon } from './monitor';
import { inspectChart, rememberChart, restoreChart } from './metrics';
import { createJobDraft, renderNewJob, jobArgs, type JobDraft } from './new-job';

type TabKey = 'new-node' | 'new-job' | 'nodes' | 'providers' | 'jobs' | 'cost' | 'storage';

interface DashboardState {
  nodes: any[];
  providers: any[];
  telemetry: Record<string, any>;
  jobs: any[];
  cost: any;
  catalog: Record<string, any>;
  storage_profiles: any[];
  tunnels: any[];
  slurm_jobs: any[];
  idle_alerts: any[];
  bridge?: { url?: string; port?: number; running?: boolean };
}

interface NodeFormState {
  provider: string;
  ssh_command: string;
  host: string;
  port: string;
  user: string;
  node_id: string;
  identity_file: string;
  password_env_var: string;
  proxy_jump: string;
  role: string;
  workdir: string;
  hourly_rate: string;
  currency: string;
  billing_mode: string;
  budget_limit: string;
  auto_shutdown_on_idle: boolean;
}

interface ProviderFormState {
  editingExisting: boolean;
  provider_id: string;
  display_name: string;
  category: string;
  form_mode: string;
  host_patterns: string;
  default_user: string;
  default_port: string;
  default_auth_type: string;
  default_identity_file: string;
  default_password_env_var: string;
  default_proxy_jump: string;
  default_workdir: string;
  default_slurm_partition: string;
  default_slurm_account: string;
  default_currency: string;
  default_billing_mode: string;
  default_hourly_rate: string;
  default_stopped_storage_hourly_rate: string;
  provider_budget_limit: string;
  default_auto_shutdown_on_idle: boolean;
  apply_to_existing_nodes: boolean;
}

const FALLBACK_PROVIDERS: any[] = [
  {
    provider_id: 'autodl',
    display_name: 'AutoDL 算力云',
    builtin: true,
    category: 'rental',
    form_mode: 'rental_password',
    host_patterns: ['*.seetacloud.com', '*.autodl.com'],
    default_role: 'direct',
    default_user: 'root',
    default_port: 22,
    default_auth_type: 'password_env',
    default_password_env_var: 'OCTOPUS_AUTODL_PASS',
    default_workdir: '/root/autodl-tmp',
    default_currency: 'CNY',
    default_billing_mode: 'per_gpu',
    default_hourly_rate: 2.3,
    default_stopped_storage_hourly_rate: 0.0,
    provider_budget_limit: null,
    default_auto_shutdown_on_idle: false,
  },
  {
    provider_id: 'runpod',
    display_name: 'RunPod',
    builtin: true,
    category: 'rental',
    form_mode: 'rental_key',
    host_patterns: ['*.runpod.io'],
    default_role: 'direct',
    default_user: 'root',
    default_port: 22,
    default_auth_type: 'key',
    default_identity_file: '~/.ssh/id_ed25519',
    default_workdir: '/workspace',
    default_currency: 'USD',
    default_billing_mode: 'per_gpu',
    default_hourly_rate: 0.44,
    default_stopped_storage_hourly_rate: 0.0,
    provider_budget_limit: null,
    default_auto_shutdown_on_idle: false,
  },
  {
    provider_id: 'vastai',
    display_name: 'Vast.ai',
    builtin: true,
    category: 'rental',
    form_mode: 'rental_key',
    host_patterns: ['*.vast.ai'],
    default_role: 'direct',
    default_user: 'root',
    default_port: 22,
    default_auth_type: 'key',
    default_identity_file: '~/.ssh/id_ed25519',
    default_workdir: '/workspace',
    default_currency: 'USD',
    default_billing_mode: 'per_gpu',
    default_hourly_rate: 0.36,
    default_stopped_storage_hourly_rate: 0.0,
    provider_budget_limit: null,
    default_auto_shutdown_on_idle: false,
  },
  {
    provider_id: 'lambda',
    display_name: 'Lambda Cloud',
    builtin: true,
    category: 'cloud',
    form_mode: 'rental_key',
    host_patterns: ['*.lambdalabs.com', '*.lambda.ai'],
    default_role: 'direct',
    default_user: 'ubuntu',
    default_port: 22,
    default_auth_type: 'key',
    default_identity_file: '~/.ssh/id_ed25519',
    default_workdir: '~/workspace',
    default_currency: 'USD',
    default_billing_mode: 'per_gpu',
    default_hourly_rate: 1.29,
    default_stopped_storage_hourly_rate: 0.0,
    provider_budget_limit: null,
    default_auto_shutdown_on_idle: false,
  },
  {
    provider_id: 'slurm',
    display_name: '高校 / 超算 Slurm 集群',
    builtin: true,
    category: 'slurm',
    form_mode: 'slurm_cluster',
    host_patterns: ['*.edu.cn', '*.edu', '*slurm*', '*hpc*'],
    default_role: 'slurm_login',
    default_user: 'student',
    default_port: 22,
    default_auth_type: 'key',
    default_identity_file: '~/.ssh/id_ed25519',
    default_workdir: '~/workspace',
    default_slurm_partition: 'gpu',
    default_slurm_account: '',
    default_currency: 'CNY',
    default_billing_mode: 'per_gpu',
    default_hourly_rate: 0.0,
    default_stopped_storage_hourly_rate: 0.0,
    provider_budget_limit: null,
    default_auto_shutdown_on_idle: false,
  },
  {
    provider_id: 'custom',
    display_name: '通用 OpenSSH / 自建主机',
    builtin: true,
    category: 'self_hosted',
    form_mode: 'direct_ssh',
    host_patterns: [],
    default_role: 'direct',
    default_user: 'root',
    default_port: 22,
    default_auth_type: 'key',
    default_identity_file: '',
    default_workdir: '~/workspace',
    default_currency: 'CNY',
    default_billing_mode: 'per_instance',
    default_hourly_rate: 0.0,
    default_stopped_storage_hourly_rate: 0.0,
    provider_budget_limit: null,
    default_auto_shutdown_on_idle: false,
  },
];

function createDefaultNodeForm(): NodeFormState {
  const p = FALLBACK_PROVIDERS[0];
  return {
    provider: p.provider_id,
    ssh_command: '',
    host: '',
    port: String(p.default_port ?? 22),
    user: p.default_user || 'root',
    node_id: '',
    identity_file: p.default_identity_file || '',
    password_env_var: p.default_password_env_var || '',
    proxy_jump: p.default_proxy_jump || '',
    role: p.default_role || 'direct',
    workdir: p.default_workdir || '/root/autodl-tmp',
    hourly_rate: Number(p.default_hourly_rate ?? 2.3).toFixed(2),
    currency: p.default_currency || 'CNY',
    billing_mode: p.default_billing_mode || 'per_gpu',
    budget_limit: '',
    auto_shutdown_on_idle: Boolean(p.default_auto_shutdown_on_idle),
  };
}

function createEmptyProviderForm(): ProviderFormState {
  return {
    editingExisting: false,
    provider_id: '',
    display_name: '',
    category: 'rental',
    form_mode: 'rental_password',
    host_patterns: '',
    default_user: 'root',
    default_port: '22',
    default_auth_type: 'password_env',
    default_identity_file: '',
    default_password_env_var: '',
    default_proxy_jump: '',
    default_workdir: '~/workspace',
    default_slurm_partition: '',
    default_slurm_account: '',
    default_currency: 'CNY',
    default_billing_mode: 'per_gpu',
    default_hourly_rate: '0.00',
    default_stopped_storage_hourly_rate: '0.00',
    provider_budget_limit: '',
    default_auto_shutdown_on_idle: false,
    apply_to_existing_nodes: true,
  };
}

const state: {
  tab: TabKey;
  loading: boolean;
  statusMsg: string;
  jobDraft: JobDraft;
  nodeFormDirty: boolean;
  nodeForm: NodeFormState;
  providerFilter: string;
  collapsedProviders: Record<string, boolean>;
  showProviderForm: boolean;
  providerForm: ProviderFormState;
  csvReport: string;
  estPreset: string;
  estRate: number;
  estCurrency: string;
  estGpus: number;
  estHours: number;
  data: DashboardState;
} = {
  tab: 'jobs',
  loading: false,
  statusMsg: '',
  jobDraft: createJobDraft(),
  nodeFormDirty: false,
  nodeForm: createDefaultNodeForm(),
  providerFilter: 'all',
  collapsedProviders: {},
  showProviderForm: false,
  providerForm: createEmptyProviderForm(),
  csvReport: '',
  estPreset: 'RTX 4090',
  estRate: 2.4,
  estCurrency: 'CNY',
  estGpus: 1,
  estHours: 4,
  data: {
    nodes: [],
    providers: [],
    telemetry: {},
    jobs: [],
    cost: {
      totals_by_currency: {},
      by_node: {},
      by_project: {},
      by_provider: {},
      sessions: [],
      budget_alerts: [],
      provider_budget_alerts: [],
      active_session_count: 0,
    },
    catalog: {},
    storage_profiles: [],
    tunnels: [],
    slurm_jobs: [],
    idle_alerts: [],
  },
};

const app = new App({ name: 'Octopus Compute', version: '0.2.0' }, {});
let canMessage = false;
let canContext = false;
let connected = false;
let returnTab: TabKey = 'jobs';
let nodeReturn: TabKey = 'nodes';

const feed = new JobFeed(
  () => connected && !document.hidden && state.tab === 'jobs' && !state.loading,
  async logId => {
    const res = await app.callServerTool({
      name: 'octopus_app_monitor', arguments: { include_metrics: true, ...(logId ? { log_job_id: logId } : {}) },
    });
    if (res.isError) throw new Error();
    return res.structuredContent;
  },
  jobs => {
    if (jobs) state.data.jobs = jobs;
    render();
  },
);

function navigate(tab: TabKey) {
  if (tab !== 'storage') hidePairingCode();
  feed.confirmStop = '';
  state.statusMsg = '';
  state.tab = tab;
  render();
  feed.refresh();
}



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

function getEffectiveProviders(): any[] {
  return Array.isArray(state.data.providers) && state.data.providers.length > 0
    ? state.data.providers
    : FALLBACK_PROVIDERS;
}

function getProviderById(providerId: string): any | undefined {
  const pid = (providerId || '').trim();
  return (
    getEffectiveProviders().find((p: any) => p.provider_id === pid) ||
    FALLBACK_PROVIDERS.find((p: any) => p.provider_id === pid)
  );
}

function getProviderDisplayName(providerId: string): string {
  const p = getProviderById(providerId);
  return p?.display_name || providerId || 'custom';
}

function categoryLabel(cat: string): string {
  switch (cat) {
    case 'rental':
      return '租赁算力 (rental)';
    case 'slurm':
      return '高校/超算 (slurm)';
    case 'self_hosted':
      return '自建机房 (self_hosted)';
    case 'cloud':
      return '公有云 (cloud)';
    default:
      return cat || 'custom';
  }
}

function formModeLabel(mode: string): string {
  switch (mode) {
    case 'rental_password':
      return '租赁密码直连';
    case 'rental_key':
      return '租赁密钥直连';
    case 'slurm_cluster':
      return '高校Slurm跳板集群';
    case 'direct_ssh':
      return '通用OpenSSH主机';
    default:
      return mode || 'direct_ssh';
  }
}

function applyProviderToNodeForm(providerId: string, resetConnectionInputs = false) {
  const p = getProviderById(providerId) || FALLBACK_PROVIDERS[FALLBACK_PROVIDERS.length - 1];
  const inferredRole =
    p.default_role ||
    (p.form_mode === 'slurm_cluster' || p.category === 'slurm' ? 'slurm_login' : 'direct');
  const nextMode = p.form_mode || 'direct_ssh';

  let nextSsh = resetConnectionInputs ? '' : state.nodeForm.ssh_command;
  let nextHost = resetConnectionInputs ? '' : state.nodeForm.host;
  if (!resetConnectionInputs) {
    if (nextMode === 'slurm_cluster' && !nextHost && nextSsh) {
      nextHost = nextSsh;
      nextSsh = '';
    } else if ((nextMode === 'rental_password' || nextMode === 'rental_key') && !nextSsh && nextHost) {
      nextSsh = nextHost;
      nextHost = '';
    }
  }

  state.nodeForm = {
    provider: p.provider_id || providerId || 'custom',
    ssh_command: nextSsh,
    host: nextHost,
    port: String(p.default_port ?? 22),
    user: p.default_user || 'root',
    node_id: resetConnectionInputs ? '' : state.nodeForm.node_id,
    identity_file: p.default_identity_file || '',
    password_env_var: p.default_password_env_var || '',
    proxy_jump: p.default_proxy_jump || '',
    role: inferredRole,
    workdir: p.default_workdir || '~/workspace',
    hourly_rate: Number(p.default_hourly_rate ?? 0).toFixed(2),
    currency: (p.default_currency || 'CNY').toUpperCase(),
    billing_mode: p.default_billing_mode || 'per_gpu',
    budget_limit: resetConnectionInputs ? '' : state.nodeForm.budget_limit,
    auto_shutdown_on_idle: Boolean(p.default_auto_shutdown_on_idle),
  };
}

function populateProviderForm(p: any) {
  state.providerForm = {
    editingExisting: true,
    provider_id: p.provider_id || '',
    display_name: p.display_name || '',
    category: p.category || 'rental',
    form_mode: p.form_mode || 'direct_ssh',
    host_patterns: Array.isArray(p.host_patterns) ? p.host_patterns.join(', ') : String(p.host_patterns || ''),
    default_user: p.default_user || 'root',
    default_port: String(p.default_port ?? 22),
    default_auth_type: p.default_auth_type || 'key',
    default_identity_file: p.default_identity_file || '',
    default_password_env_var: p.default_password_env_var || '',
    default_proxy_jump: p.default_proxy_jump || '',
    default_workdir: p.default_workdir || '~/workspace',
    default_slurm_partition: p.default_slurm_partition || '',
    default_slurm_account: p.default_slurm_account || '',
    default_currency: (p.default_currency || 'CNY').toUpperCase(),
    default_billing_mode: p.default_billing_mode || 'per_gpu',
    default_hourly_rate: Number(p.default_hourly_rate ?? 0).toFixed(2),
    default_stopped_storage_hourly_rate: Number(p.default_stopped_storage_hourly_rate ?? 0).toFixed(2),
    provider_budget_limit:
      p.provider_budget_limit !== null && p.provider_budget_limit !== undefined && p.provider_budget_limit !== ''
        ? String(p.provider_budget_limit)
        : '',
    default_auto_shutdown_on_idle: Boolean(p.default_auto_shutdown_on_idle),
    apply_to_existing_nodes: false,
  };
}

interface CurrencyBucket {
  total_cost: number;
  active_cost: number;
  idle_cost: number;
  current_burn_rate_per_hour: number;
  total_hours: number;
  idle_hours: number;
}

function emptyBucket(): CurrencyBucket {
  return {
    total_cost: 0,
    active_cost: 0,
    idle_cost: 0,
    current_burn_rate_per_hour: 0,
    total_hours: 0,
    idle_hours: 0,
  };
}

function extractCurrencyMap(entry: any, fallbackCur = 'CNY'): Record<string, CurrencyBucket> {
  if (!entry || typeof entry !== 'object') return {};
  if (entry.totals_by_currency && typeof entry.totals_by_currency === 'object') {
    const out: Record<string, CurrencyBucket> = {};
    for (const [c, b] of Object.entries(entry.totals_by_currency as Record<string, any>)) {
      if (b && typeof b === 'object') {
        out[c.toUpperCase()] = {
          total_cost: Number(b.total_cost || 0),
          active_cost: Number(b.active_cost || 0),
          idle_cost: Number(b.idle_cost || 0),
          current_burn_rate_per_hour: Number(b.current_burn_rate_per_hour || 0),
          total_hours: Number(b.total_hours || 0),
          idle_hours: Number(b.idle_hours || 0),
        };
      }
    }
    if (Object.keys(out).length > 0) return out;
  }
  if (typeof entry.total_cost === 'number' && entry.currency && entry.currency !== 'MIXED') {
    const cur = String(entry.currency || fallbackCur).toUpperCase();
    return {
      [cur]: {
        total_cost: Number(entry.total_cost || 0),
        active_cost: Number(entry.active_cost || 0),
        idle_cost: Number(entry.idle_cost || 0),
        current_burn_rate_per_hour: Number(entry.current_burn_rate_per_hour || 0),
        total_hours: Number(entry.total_hours || 0),
        idle_hours: Number(entry.idle_hours || 0),
      },
    };
  }
  const directOut: Record<string, CurrencyBucket> = {};
  for (const [k, v] of Object.entries(entry)) {
    if (v && typeof v === 'object' && typeof (v as any).total_cost === 'number') {
      directOut[k.toUpperCase()] = {
        total_cost: Number((v as any).total_cost || 0),
        active_cost: Number((v as any).active_cost || 0),
        idle_cost: Number((v as any).idle_cost || 0),
        current_burn_rate_per_hour: Number((v as any).current_burn_rate_per_hour || 0),
        total_hours: Number((v as any).total_hours || 0),
        idle_hours: Number((v as any).idle_hours || 0),
      };
    }
  }
  return directOut;
}

function getProviderCurrencyMap(providerId: string): Record<string, CurrencyBucket> {
  const byProv = state.data.cost?.by_provider;
  if (byProv && typeof byProv === 'object' && byProv[providerId]) {
    const provCur = getProviderById(providerId)?.default_currency || 'CNY';
    return extractCurrencyMap(byProv[providerId], provCur);
  }
  // Fallback aggregation from cost.by_node for nodes belonging to this provider
  const byNode = state.data.cost?.by_node || {};
  const acc: Record<string, CurrencyBucket> = {};
  for (const n of state.data.nodes) {
    if ((n.provider || 'custom') !== providerId) continue;
    const nodeEntry = byNode[n.node_id];
    if (!nodeEntry) continue;
    const nodeCurMap = extractCurrencyMap(nodeEntry, n.cost_policy?.currency || 'CNY');
    for (const [cur, b] of Object.entries(nodeCurMap)) {
      if (!acc[cur]) acc[cur] = emptyBucket();
      acc[cur].total_cost += b.total_cost;
      acc[cur].active_cost += b.active_cost;
      acc[cur].idle_cost += b.idle_cost;
      acc[cur].current_burn_rate_per_hour += b.current_burn_rate_per_hour;
      acc[cur].total_hours += b.total_hours;
      acc[cur].idle_hours += b.idle_hours;
    }
  }
  return acc;
}

function getPrimaryBucketForCurrency(
  curMap: Record<string, CurrencyBucket>,
  preferredCur = 'CNY'
): { currency: string; bucket: CurrencyBucket } {
  const norm = (preferredCur || 'CNY').toUpperCase();
  if (curMap[norm]) {
    return { currency: norm, bucket: curMap[norm] };
  }
  const keys = Object.keys(curMap);
  if (keys.length === 1) {
    return { currency: keys[0], bucket: curMap[keys[0]] };
  }
  return { currency: norm, bucket: emptyBucket() };
}

function formatCurrencyMapShort(curMap: Record<string, CurrencyBucket>, defaultCur = 'CNY'): string {
  const keys = Object.keys(curMap);
  if (!keys.length) {
    return `${currencySymbol(defaultCur)}0.00`;
  }
  return keys
    .map((cur) => `${currencySymbol(cur)}${curMap[cur].total_cost.toFixed(2)}`)
    .join(' + ');
}

function formatBurnRateShort(curMap: Record<string, CurrencyBucket>, defaultCur = 'CNY'): string {
  const keys = Object.keys(curMap);
  if (!keys.length) {
    return `${currencySymbol(defaultCur)}0.00/h`;
  }
  return keys
    .map((cur) => `${currencySymbol(cur)}${curMap[cur].current_burn_rate_per_hour.toFixed(2)}/h`)
    .join(' + ');
}

function mergePayload(payload: any) {
  if (!payload || typeof payload !== 'object') return;
  const hadProviders = state.data.providers.length > 0;
  if (Array.isArray(payload.nodes)) state.data.nodes = payload.nodes;
  if (Array.isArray(payload.providers)) {
    state.data.providers = payload.providers;
    if (!hadProviders && payload.providers.length > 0 && !state.nodeFormDirty) {
      const targetId = payload.providers.some((p: any) => p.provider_id === state.nodeForm.provider)
        ? state.nodeForm.provider
        : payload.providers[0].provider_id;
      applyProviderToNodeForm(targetId, false);
    }
  }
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
  if (payload.bridge && typeof payload.bridge === 'object') {
    const { url, port, running } = payload.bridge;
    state.data.bridge = { url, port, running };
  }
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
    if (res?.isError) {
      const errTxt = res?.content?.[0]?.text || 'Tool returned an error';
      state.statusMsg = `Error: ${errTxt}`;
    } else {
      state.statusMsg = name === 'octopus_app_shutdown_node' ? res?.content?.[0]?.text || '' : '';
    }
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
  const activeProviders = new Set(nodes.map((n: any) => n.provider || 'custom')).size;

  return `
    <div class="kpi-grid">
      <div class="kpi">
        <div class="kpi-label">算力节点 (Nodes)</div>
        <div class="kpi-val">${nodes.length} <span style="font-size:12px;font-weight:400;color:var(--text-secondary)">(${reachable} online)</span></div>
        <div class="kpi-sub">${activeProviders} 个平台 · ${totalGpus} GPUs (${idleGpus} 空闲)</div>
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
  const providerAlerts = state.data.cost?.provider_budget_alerts || [];
  const budgetAlerts = state.data.cost?.budget_alerts || [];
  const idleAlerts = (state.data.idle_alerts || []).filter((a: any) => a.alert);
  const msgs: string[] = [];
  let hasCritical = false;

  for (const p of providerAlerts) {
    const pid = p.provider_id || p.provider || 'unknown';
    const dispName = p.display_name || getProviderDisplayName(pid);
    const label = dispName !== pid ? `${dispName} (${pid})` : pid;
    const limit = Number(p.budget_limit || p.provider_budget_limit || 0);
    const spent = Number(p.spent || 0);
    const pct = Number(p.usage_pct ?? p.pct ?? (limit > 0 ? (spent / limit) * 100 : 0));
    if (p.level === 'critical' || p.severity === 'critical' || pct >= 100) hasCritical = true;
    const sym = currencySymbol(p.currency || 'CNY');
    msgs.push(
      `平台预算预警 [${esc(label)}]: 已消耗 ${sym}${spent.toFixed(2)} / 平台限额 ${sym}${limit.toFixed(2)} (${pct.toFixed(0)}%)`
    );
  }

  for (const b of budgetAlerts) {
    const limit = Number(b.budget_limit || 0);
    const spent = Number(b.spent || 0);
    const pct = Number(b.usage_pct ?? b.pct ?? (limit > 0 ? (spent / limit) * 100 : 0));
    if (b.level === 'critical' || b.severity === 'critical' || pct >= 100) hasCritical = true;
    const sym = currencySymbol(b.currency || 'CNY');
    msgs.push(
      `节点预算预警 [${esc(b.node_id)}]: 已消耗 ${sym}${spent.toFixed(2)} / 节点限额 ${sym}${limit.toFixed(2)} (${pct.toFixed(0)}%)`
    );
  }

  for (const a of idleAlerts) {
    const node = esc(a.node_id);
    if (a.shutdown?.ok) {
      msgs.push(`[${node}] 已执行空闲关机命令，请在云平台确认是否已停止扣费。`);
    } else if (a.shutdown) {
      hasCritical = true;
      msgs.push(`[${node}] 自动关机未确认，本地记账状态未变。请检查云平台。`);
    } else if (a.reason === 'Unfinished Octopus jobs') {
      msgs.push(`[${node}] 仍有未结束的作业，已跳过空闲关机。`);
    } else {
      msgs.push(`[${node}] 已连续空闲 ${Number(a.idle_minutes).toFixed(1)} 分钟，请检查是否还需保留实例。`);
    }
  }

  if (!msgs.length) return '';
  return `<div class="alert-banner ${hasCritical ? 'critical' : ''}">${msgs.join('<br/>')}</div>`;
}

function renderDynamicAddNodeForm(): string {
  const providers = getEffectiveProviders();
  const nf = state.nodeForm;
  const selectedProv = getProviderById(nf.provider) || providers[0];
  const formMode = selectedProv?.form_mode || 'direct_ssh';

  const providerOptions = providers
    .map(
      (p: any) =>
        `<option value="${esc(p.provider_id)}" ${p.provider_id === nf.provider ? 'selected' : ''}>${esc(p.display_name)} (${esc(p.provider_id)} · ${esc(formModeLabel(p.form_mode))})</option>`
    )
    .join('');

  const costFieldsHtml = `
    <div>
      <label>单价 (每小时)</label>
      <input id="inp-rate" data-node-field="hourly_rate" type="number" step="0.01" value="${esc(nf.hourly_rate)}" />
    </div>
    <div>
      <label>币种</label>
      <select id="inp-currency" data-node-field="currency">
        <option value="CNY" ${nf.currency === 'CNY' ? 'selected' : ''}>CNY (¥)</option>
        <option value="USD" ${nf.currency === 'USD' ? 'selected' : ''}>USD ($)</option>
      </select>
    </div>
    <div>
      <label>计费维度</label>
      <select id="inp-billing-mode" data-node-field="billing_mode">
        <option value="per_gpu" ${nf.billing_mode === 'per_gpu' ? 'selected' : ''}>按 GPU 小时</option>
        <option value="per_instance" ${nf.billing_mode === 'per_instance' ? 'selected' : ''}>按整机小时</option>
      </select>
    </div>
    <div>
      <label>节点预算上限 (可选)</label>
      <input id="inp-budget-limit" data-node-field="budget_limit" type="number" step="1" placeholder="如 100.00 (留空不限)" value="${esc(nf.budget_limit)}" />
    </div>
  `;

  const autoShutdownCheckbox = `
    <div class="checkbox-group">
      <label class="checkbox-label">
        <input id="inp-auto-shutdown" data-node-field="auto_shutdown_on_idle" type="checkbox" ${nf.auto_shutdown_on_idle ? 'checked' : ''} />
        <span>GPU 持续空闲时自动关机（仅限专用节点）</span>
      </label>
    </div>
  `;

  let modeSpecificHtml = '';
  let slurmHintHtml = '';

  if (formMode === 'rental_password') {
    modeSpecificHtml = `
      <div style="grid-column: 1 / -1;">
        <label>SSH 直连串 (粘贴平台复制的 SSH 命令)</label>
        <input id="inp-ssh" data-node-field="ssh_command" placeholder="ssh -p 38122 root@connect.westb.seetacloud.com" value="${esc(nf.ssh_command)}" />
      </div>
      <div>
        <label>节点 ID（可选）</label>
        <input id="inp-node-id" data-node-field="node_id" placeholder="${esc(nf.provider)}-4090-1" value="${esc(nf.node_id)}" />
      </div>
      <div>
        <label>密码变量名（~/.env）</label>
        <input id="inp-pass-env" data-node-field="password_env_var" placeholder="${esc(selectedProv?.default_password_env_var || 'OCTOPUS_SSH_PASS')}" value="${esc(nf.password_env_var)}" />
      </div>
      <div>
        <label>工作目录</label>
        <input id="inp-workdir" data-node-field="workdir" placeholder="/root/autodl-tmp" value="${esc(nf.workdir)}" />
      </div>
      ${costFieldsHtml}
    `;
  } else if (formMode === 'rental_key') {
    modeSpecificHtml = `
      <div style="grid-column: 1 / -1;">
        <label>SSH 连接串 (支持带 -p / -i 参数的直连命令或 user@host)</label>
        <input id="inp-ssh" data-node-field="ssh_command" placeholder="ssh root@194.68.245.12 -p 22110 -i ~/.ssh/id_ed25519" value="${esc(nf.ssh_command)}" />
      </div>
      <div>
        <label>节点 ID (可选)</label>
        <input id="inp-node-id" data-node-field="node_id" placeholder="${esc(nf.provider)}-h100-1" value="${esc(nf.node_id)}" />
      </div>
      <div>
        <label>SSH 私钥路径 (IdentityFile)</label>
        <input id="inp-identity-file" data-node-field="identity_file" placeholder="~/.ssh/id_ed25519" value="${esc(nf.identity_file)}" />
      </div>
      <div>
        <label>工作目录 (Workdir)</label>
        <input id="inp-workdir" data-node-field="workdir" placeholder="/workspace" value="${esc(nf.workdir)}" />
      </div>
      ${costFieldsHtml}
    `;
  } else if (formMode === 'slurm_cluster') {
    const part = selectedProv?.default_slurm_partition || '(未指定默认分区)';
    const acct = selectedProv?.default_slurm_account || '(默认账户)';
    const qos = selectedProv?.default_slurm_qos ? ` · QoS: ${selectedProv.default_slurm_qos}` : '';
    slurmHintHtml = `
      <div class="form-hint">
        继承 <strong>${esc(selectedProv?.display_name || nf.provider)}</strong> Slurm 模板参数：默认分区 Partition = <code>${esc(part)}</code> · 账户 Account = <code>${esc(acct)}</code>${esc(qos)} · 节点角色 = <code>slurm_login</code>
      </div>
    `;
    modeSpecificHtml = `
      <div style="grid-column: 1 / -1;">
        <label>登录节点 Host (或完整 SSH 连接串)</label>
        <input id="inp-host" data-node-field="host" placeholder="login.hpc.pku.edu.cn 或 ssh stu01@login.hpc.pku.edu.cn -p 22" value="${esc(nf.host)}" />
      </div>
      <div>
        <label>节点 ID (可选)</label>
        <input id="inp-node-id" data-node-field="node_id" placeholder="${esc(nf.provider)}-login" value="${esc(nf.node_id)}" />
      </div>
      <div>
        <label>学号 / 用户名 (User)</label>
        <input id="inp-user" data-node-field="user" placeholder="student01" value="${esc(nf.user)}" />
      </div>
      <div>
        <label>端口 (Port)</label>
        <input id="inp-port" data-node-field="port" type="number" value="${esc(nf.port)}" />
      </div>
      <div>
        <label>跳板机 (ProxyJump, 可选)</label>
        <input id="inp-proxy-jump" data-node-field="proxy_jump" placeholder="stu01@bastion.edu.cn:22" value="${esc(nf.proxy_jump)}" />
      </div>
      <div>
        <label>SSH 私钥路径 (IdentityFile, 可选)</label>
        <input id="inp-identity-file" data-node-field="identity_file" placeholder="~/.ssh/id_ed25519" value="${esc(nf.identity_file)}" />
      </div>
      <div>
        <label>或密码环境变量 (~/.env, 免密留空)</label>
        <input id="inp-pass-env" data-node-field="password_env_var" placeholder="OCTOPUS_HPC_PASS" value="${esc(nf.password_env_var)}" />
      </div>
      <div>
        <label>共享工作目录 (Workdir)</label>
        <input id="inp-workdir" data-node-field="workdir" placeholder="~/workspace" value="${esc(nf.workdir)}" />
      </div>
    `;
  } else {
    // direct_ssh
    modeSpecificHtml = `
      <div style="grid-column: 1 / -1;">
        <label>方式 A：SSH 连接串 (填写后自动解析，或留空并在下方填写 Host/Port/User)</label>
        <input id="inp-ssh" data-node-field="ssh_command" placeholder="ssh -p 22 ubuntu@10.0.0.12 -J jump-host" value="${esc(nf.ssh_command)}" />
      </div>
      <div>
        <label>方式 B：主机地址 (Host)</label>
        <input id="inp-host" data-node-field="host" placeholder="10.0.0.12 或 gpu01.lab.local" value="${esc(nf.host)}" />
      </div>
      <div>
        <label>端口 (Port)</label>
        <input id="inp-port" data-node-field="port" type="number" value="${esc(nf.port)}" />
      </div>
      <div>
        <label>用户名 (User)</label>
        <input id="inp-user" data-node-field="user" placeholder="root" value="${esc(nf.user)}" />
      </div>
      <div>
        <label>节点 ID (可选)</label>
        <input id="inp-node-id" data-node-field="node_id" placeholder="lab-a100-01" value="${esc(nf.node_id)}" />
      </div>
      <div>
        <label>跳板机 (ProxyJump, 可选)</label>
        <input id="inp-proxy-jump" data-node-field="proxy_jump" placeholder="bastion-alias 或 user@jump:22" value="${esc(nf.proxy_jump)}" />
      </div>
      <div>
        <label>SSH 私钥路径 (IdentityFile, 可选)</label>
        <input id="inp-identity-file" data-node-field="identity_file" placeholder="~/.ssh/id_ed25519" value="${esc(nf.identity_file)}" />
      </div>
      <div>
        <label>密码环境变量 (~/.env, 免密留空)</label>
        <input id="inp-pass-env" data-node-field="password_env_var" placeholder="OCTOPUS_LAB_PASS" value="${esc(nf.password_env_var)}" />
      </div>
      <div>
        <label>节点角色</label>
        <select id="inp-role" data-node-field="role">
          <option value="direct" ${nf.role === 'direct' ? 'selected' : ''}>直连算力机 (Direct GPU)</option>
          <option value="slurm_login" ${nf.role === 'slurm_login' ? 'selected' : ''}>Slurm 集群登录节点</option>
        </select>
      </div>
      <div>
        <label>工作目录 (Workdir)</label>
        <input id="inp-workdir" data-node-field="workdir" placeholder="~/workspace" value="${esc(nf.workdir)}" />
      </div>
      ${costFieldsHtml}
    `;
  }

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>连接设置</span>
          <span class="badge info">${esc(formModeLabel(formMode))}</span>
        </div>
        <div class="actions">
          <button class="btn-sm" data-action="goto-providers">配置平台模板</button>

        </div>
      </div>
      <div class="form-grid">
        <div style="grid-column: 1 / -1;">
          <label>算力平台</label>
          <select id="inp-provider">${providerOptions}</select>
        </div>
        ${modeSpecificHtml}
      </div>
      ${slurmHintHtml}
      ${formMode !== 'slurm_cluster' ? autoShutdownCheckbox : ''}
      <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
        <button class="primary" data-action="submit-add-node" ${state.loading ? 'disabled' : ''}>保存节点</button>
        <button data-action="import-ssh-config" ${state.loading ? 'disabled' : ''}>从 ~/.ssh/config 自动导入</button>
      </div>
    </div>
  `;
}

function renderNodeCard(n: any, activeNodeIds: Set<string>): string {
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

  const authDetail = n.password_env_var
    ? ` (${n.password_env_var})`
    : n.identity_file
    ? ` (${n.identity_file})`
    : '';
  const jumpDetail = n.proxy_jump ? ` · ProxyJump: <code>${esc(n.proxy_jump)}</code>` : '';
  const budgetDetail =
    n.cost_policy?.budget_limit !== null && n.cost_policy?.budget_limit !== undefined && Number(n.cost_policy.budget_limit) > 0
      ? ` · 预算上限: <code>${sym}${Number(n.cost_policy.budget_limit).toFixed(2)}</code>`
      : '';

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>${esc(n.node_id)}</span>
          <span class="badge info">${esc(n.provider || 'custom')}</span>
          ${n.role === 'slurm_login' ? '<span class="badge">Slurm</span>' : ''}
          ${n.lifecycle?.auto_shutdown_on_idle ? '<span class="badge">空闲自关机</span>' : ''}
          ${reachBadge}
          <span class="badge ${isBilling ? 'warn' : ''}">${sym}${rate}${modeLbl}${isBilling ? ' · 计费中' : ''}</span>
        </div>
        <div class="actions">
          <button data-action="probe-node" data-node="${esc(n.node_id)}">探测 GPU</button>
          <button data-action="toggle-billing" data-node="${esc(n.node_id)}" data-active="${isBilling ? '1' : '0'}">${isBilling ? '停止本地记账' : '开始本地记账'}</button>
          ${canContext ? `<button data-action="attach-node" data-node="${esc(n.node_id)}">附加到对话</button>` : ''}
          ${canMessage ? `<button data-action="ask-run" data-node="${esc(n.node_id)}">调度任务</button>` : ''}
          <button class="danger" data-action="shutdown-node" data-node="${esc(n.node_id)}" ${state.loading ? 'disabled' : ''}>请求关机</button>
        </div>
      </div>
      <div style="color:var(--text-secondary);font-size:11.5px;">
        <code>${esc(n.user)}@${esc(n.host)}:${esc(n.port)}</code>${jumpDetail} · Auth: <code>${esc(n.auth_type)}${esc(authDetail)}</code> · Workdir: <code>${esc(n.workdir)}</code>${budgetDetail}
      </div>
      ${gpuHtml}
    </div>
  `;
}

function renderNodesTab(): string {
  const allNodes = state.data.nodes;

  // Group all nodes by provider to build filter pills
  const countsByProvider: Record<string, number> = {};
  for (const n of allNodes) {
    const pid = n.provider || 'custom';
    countsByProvider[pid] = (countsByProvider[pid] || 0) + 1;
  }

  // Order provider keys by configured provider list first, then remaining
  const configuredOrder = getEffectiveProviders().map((p: any) => p.provider_id);
  const activeProviderIds = Object.keys(countsByProvider).sort((a, b) => {
    const ia = configuredOrder.indexOf(a);
    const ib = configuredOrder.indexOf(b);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return a.localeCompare(b);
  });

  if (state.providerFilter !== 'all' && !countsByProvider[state.providerFilter]) {
    state.providerFilter = 'all';
  }

  const topControls = `
    <div class="actions" style="margin-bottom:12px">
      <button data-action="probe-fleet" ${state.loading ? 'disabled' : ''}>探测全部 GPU</button>
      <button data-action="import-ssh-config" ${state.loading ? 'disabled' : ''}>导入 SSH 配置</button>
      ${canContext ? '<button data-action="attach-fleet">附加算力摘要</button>' : ''}
    </div>`;

  const filterBarHtml = allNodes.length
    ? `
      <div class="filter-bar">
        <div class="pill-list">
          <button class="pill ${state.providerFilter === 'all' ? 'active' : ''}" data-action="filter-provider" data-provider="all">
            全部 (${allNodes.length})
          </button>
          ${activeProviderIds
            .map(
              (pid) => `
              <button class="pill ${state.providerFilter === pid ? 'active' : ''}" data-action="filter-provider" data-provider="${esc(pid)}">
                ${esc(getProviderDisplayName(pid))} (${countsByProvider[pid]})
              </button>
            `
            )
            .join('')}
        </div>
        <button class="btn-sm" data-action="goto-providers">管理平台模板</button>
      </div>
    `
    : '';

  if (!allNodes.length) {
    return (
      topControls +
      `<div class="empty">暂未注册云算力节点。点击上方「新建节点」按平台模板快速接入 AutoDL / RunPod / 高校 Slurm 集群，或前往「平台模板」定制专属集群参数。</div>`
    );
  }

  const activeNodeIds = new Set<string>(
    (state.data.cost?.sessions || [])
      .filter((s: any) => s.state === 'active')
      .map((s: any) => s.node_id)
  );

  const visibleProviderIds =
    state.providerFilter === 'all'
      ? activeProviderIds
      : activeProviderIds.filter((pid) => pid === state.providerFilter);

  const groupedSectionsHtml = visibleProviderIds
    .map((pid) => {
      const groupNodes = allNodes.filter((n: any) => (n.provider || 'custom') === pid);
      const provProfile = getProviderById(pid);
      const displayName = getProviderDisplayName(pid);
      const isCollapsed = Boolean(state.collapsedProviders[pid]);

      let onlineCount = 0;
      let groupTotalGpus = 0;
      let groupIdleGpus = 0;
      for (const n of groupNodes) {
        const tel = state.data.telemetry[n.node_id];
        if (tel?.reachable) {
          onlineCount++;
          for (const g of tel.gpus || []) {
            groupTotalGpus++;
            if ((g.utilization_gpu_pct ?? 0) <= 5 && (g.memory_used_mib ?? 0) <= 512) {
              groupIdleGpus++;
            }
          }
        }
      }

      const defaultCur = provProfile?.default_currency || groupNodes[0]?.cost_policy?.currency || 'CNY';
      const curMap = getProviderCurrencyMap(pid);
      const spendStr = formatCurrencyMapShort(curMap, defaultCur);
      const burnStr = formatBurnRateShort(curMap, defaultCur);

      let budgetBadge = '';
      const limit = Number(provProfile?.provider_budget_limit ?? 0);
      if (limit > 0) {
        const { currency: bCur, bucket } = getPrimaryBucketForCurrency(curMap, defaultCur);
        const pct = Math.min(999, (bucket.total_cost / limit) * 100);
        const bCls = pct >= 100 ? 'err' : pct >= 80 ? 'warn' : 'info';
        budgetBadge = `<span class="badge ${bCls}">预算 ${currencySymbol(bCur)}${bucket.total_cost.toFixed(2)}/${currencySymbol(bCur)}${limit.toFixed(2)} (${pct.toFixed(0)}%)</span>`;
      }

      const cardsHtml = isCollapsed
        ? ''
        : `<div class="provider-group-body">${groupNodes.map((n: any) => renderNodeCard(n, activeNodeIds)).join('')}</div>`;

      return `
        <div class="provider-group ${isCollapsed ? 'collapsed' : 'expanded'}">
          <div class="provider-group-header">
            <button class="provider-group-toggle" data-action="toggle-provider-group" data-provider="${esc(pid)}">
              <span class="fold-arrow">${isCollapsed ? '▸' : '▾'}</span>
              <span>${esc(displayName)}</span>
              <code>(${esc(pid)})</code>
            </button>
            <div class="provider-group-meta">
              <span class="badge ${onlineCount > 0 ? 'ok' : ''}">${groupNodes.length} 节点 · ${onlineCount} 在线</span>
              <span class="badge">${groupTotalGpus} GPUs · ${groupIdleGpus} 空闲</span>
              <span class="badge info">支出 ${esc(spendStr)} · 燃烧率 ${esc(burnStr)}</span>
              ${budgetBadge}
              <button class="primary btn-sm" data-action="add-node-for-provider" data-provider="${esc(pid)}">+ 添加节点</button>
            </div>
          </div>
          ${cardsHtml}
        </div>
      `;
    })
    .join('');

  return topControls + filterBarHtml + groupedSectionsHtml;
}

function renderProviderEditorForm(): string {
  const pf = state.providerForm;
  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>${pf.editingExisting ? `编辑平台模板: ${esc(pf.display_name || pf.provider_id)}` : '+ 新建自定义算力平台模板 (Provider Profile)'}</span>
        </div>
        <button class="btn-sm" data-action="close-provider-form">取消 / 收起</button>
      </div>
      <div class="form-grid">
        <div class="form-divider">1. 平台标识与表单模式</div>
        <div>
          <label>平台 ID (provider_id 英文标识)</label>
          <input id="prov-id" data-prov-field="provider_id" placeholder="pku-hpc / aliyun-pai" value="${esc(pf.provider_id)}" />
        </div>
        <div>
          <label>平台显示名称 (display_name)</label>
          <input id="prov-display-name" data-prov-field="display_name" placeholder="北大未名 Slurm 集群" value="${esc(pf.display_name)}" />
        </div>
        <div>
          <label>平台类别 (category)</label>
          <select id="prov-category" data-prov-field="category">
            <option value="rental" ${pf.category === 'rental' ? 'selected' : ''}>rental (GPU 租赁平台)</option>
            <option value="slurm" ${pf.category === 'slurm' ? 'selected' : ''}>slurm (高校 / 超算 Slurm)</option>
            <option value="self_hosted" ${pf.category === 'self_hosted' ? 'selected' : ''}>self_hosted (实验室 / 自建服务器)</option>
            <option value="cloud" ${pf.category === 'cloud' ? 'selected' : ''}>cloud (公有云厂商)</option>
          </select>
        </div>
        <div>
          <label>加节点表单模式 (form_mode)</label>
          <select id="prov-form-mode" data-prov-field="form_mode">
            <option value="rental_password" ${pf.form_mode === 'rental_password' ? 'selected' : ''}>租赁密码直连 (rental_password)</option>
            <option value="rental_key" ${pf.form_mode === 'rental_key' ? 'selected' : ''}>租赁密钥直连 (rental_key)</option>
            <option value="slurm_cluster" ${pf.form_mode === 'slurm_cluster' ? 'selected' : ''}>高校Slurm跳板集群 (slurm_cluster)</option>
            <option value="direct_ssh" ${pf.form_mode === 'direct_ssh' ? 'selected' : ''}>通用OpenSSH主机 (direct_ssh)</option>
          </select>
        </div>
        <div style="grid-column: 1 / -1;">
          <label>主机域名/IP 自动识别通配规则 (host_patterns，逗号分隔)</label>
          <input id="prov-host-patterns" data-prov-field="host_patterns" placeholder="*.hpc.pku.edu.cn, 162.105.*" value="${esc(pf.host_patterns)}" />
        </div>

        <div class="form-divider">2. 默认 SSH 连接、跳板机与工作目录 / Slurm 参数</div>
        <div>
          <label>默认用户名 (default_user)</label>
          <input id="prov-user" data-prov-field="default_user" placeholder="root / student" value="${esc(pf.default_user)}" />
        </div>
        <div>
          <label>默认端口 (default_port)</label>
          <input id="prov-port" data-prov-field="default_port" type="number" value="${esc(pf.default_port)}" />
        </div>
        <div>
          <label>默认认证类型 (default_auth_type)</label>
          <select id="prov-auth-type" data-prov-field="default_auth_type">
            <option value="key" ${pf.default_auth_type === 'key' ? 'selected' : ''}>SSH 私钥免密 (key)</option>
            <option value="password_env" ${pf.default_auth_type === 'password_env' ? 'selected' : ''}>环境变量密码 (password_env)</option>
            <option value="ssh_config" ${pf.default_auth_type === 'ssh_config' ? 'selected' : ''}>~/.ssh/config 别名 (ssh_config)</option>
          </select>
        </div>
        <div>
          <label>默认私钥路径 (default_identity_file)</label>
          <input id="prov-identity-file" data-prov-field="default_identity_file" placeholder="~/.ssh/id_ed25519" value="${esc(pf.default_identity_file)}" />
        </div>
        <div>
          <label>默认密码变量名 (default_password_env_var)</label>
          <input id="prov-pass-env" data-prov-field="default_password_env_var" placeholder="OCTOPUS_HPC_PASS" value="${esc(pf.default_password_env_var)}" />
        </div>
        <div>
          <label>默认跳板机 (default_proxy_jump)</label>
          <input id="prov-proxy-jump" data-prov-field="default_proxy_jump" placeholder="user@bastion.edu.cn:22" value="${esc(pf.default_proxy_jump)}" />
        </div>
        <div>
          <label>默认工作目录 (default_workdir)</label>
          <input id="prov-workdir" data-prov-field="default_workdir" placeholder="/root/autodl-tmp 或 ~/workspace" value="${esc(pf.default_workdir)}" />
        </div>
        <div>
          <label>Slurm 默认分区 (default_slurm_partition)</label>
          <input id="prov-slurm-partition" data-prov-field="default_slurm_partition" placeholder="gpu-a100 (非 Slurm 留空)" value="${esc(pf.default_slurm_partition)}" />
        </div>
        <div>
          <label>Slurm 默认账户 (default_slurm_account)</label>
          <input id="prov-slurm-account" data-prov-field="default_slurm_account" placeholder="lab_acct (非 Slurm 留空)" value="${esc(pf.default_slurm_account)}" />
        </div>

        <div class="form-divider">3. 默认计费费率、平台总预算与生命周期策略</div>
        <div>
          <label>默认币种 (default_currency)</label>
          <select id="prov-currency" data-prov-field="default_currency">
            <option value="CNY" ${pf.default_currency === 'CNY' ? 'selected' : ''}>CNY (¥)</option>
            <option value="USD" ${pf.default_currency === 'USD' ? 'selected' : ''}>USD ($)</option>
          </select>
        </div>
        <div>
          <label>计费维度 (default_billing_mode)</label>
          <select id="prov-billing-mode" data-prov-field="default_billing_mode">
            <option value="per_gpu" ${pf.default_billing_mode === 'per_gpu' ? 'selected' : ''}>按 GPU 小时</option>
            <option value="per_instance" ${pf.default_billing_mode === 'per_instance' ? 'selected' : ''}>按整机小时</option>
          </select>
        </div>
        <div>
          <label>默认每小时单价 (default_hourly_rate)</label>
          <input id="prov-hourly-rate" data-prov-field="default_hourly_rate" type="number" step="0.01" value="${esc(pf.default_hourly_rate)}" />
        </div>
        <div>
          <label>关机占盘存储费/h (stopped_storage_rate)</label>
          <input id="prov-storage-rate" data-prov-field="default_stopped_storage_hourly_rate" type="number" step="0.01" value="${esc(pf.default_stopped_storage_hourly_rate)}" />
        </div>
        <div>
          <label>平台总预算上限 (provider_budget_limit)</label>
          <input id="prov-budget-limit" data-prov-field="provider_budget_limit" type="number" step="1" placeholder="如 500.00 (留空不限)" value="${esc(pf.provider_budget_limit)}" />
        </div>
      </div>

      <div class="checkbox-group">
        <label class="checkbox-label">
          <input id="prov-auto-shutdown" data-prov-field="default_auto_shutdown_on_idle" type="checkbox" ${pf.default_auto_shutdown_on_idle ? 'checked' : ''} />
          <span>默认开启空闲超时自动关机 (default_auto_shutdown_on_idle)</span>
        </label>
        <label class="checkbox-label">
          <input id="prov-apply-existing" data-prov-field="apply_to_existing_nodes" type="checkbox" ${pf.apply_to_existing_nodes ? 'checked' : ''} />
          <span>保存后立即同步费率与生命周期策略至该平台已有节点 (apply_to_existing_nodes)</span>
        </label>
      </div>

      <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
        <button class="primary" data-action="submit-provider-form" ${state.loading ? 'disabled' : ''}>保存平台模板</button>
        <button data-action="close-provider-form">取消</button>
      </div>
    </div>
  `;
}

function renderProvidersTab(): string {
  const providers = getEffectiveProviders();
  const nodeCountMap: Record<string, number> = {};
  for (const n of state.data.nodes) {
    const pid = n.provider || 'custom';
    nodeCountMap[pid] = (nodeCountMap[pid] || 0) + 1;
  }

  const headerActions = `
    <div style="margin-bottom:10px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <button class="primary" data-action="open-new-provider">+ 新建自定义 Provider / 编辑模板</button>
        <button data-action="refresh-all" ${state.loading ? 'disabled' : ''}>刷新平台列表</button>
      </div>
      <span style="font-size:11.5px;color:var(--text-secondary);">共 ${providers.length} 个算力平台模板（支持域名自动归类、认证预设与平台级预算控制）</span>
    </div>
  `;

  const formHtml = state.showProviderForm ? renderProviderEditorForm() : '';

  const cardsHtml = providers
    .map((p: any) => {
      const pid = p.provider_id;
      const nodeCount = nodeCountMap[pid] || 0;
      const defCur = (p.default_currency || 'CNY').toUpperCase();
      const sym = currencySymbol(defCur);
      const rate = Number(p.default_hourly_rate ?? 0).toFixed(2);
      const modeLbl = p.default_billing_mode === 'per_gpu' ? '/GPU·h' : '/h';
      const patterns = Array.isArray(p.host_patterns) && p.host_patterns.length ? p.host_patterns.join(', ') : '(无域名自动匹配)';

      const authParts = [`${p.default_user || 'root'}:${p.default_port ?? 22}`, `${p.default_auth_type || 'key'}`];
      if (p.default_password_env_var) authParts.push(`env:${p.default_password_env_var}`);
      if (p.default_identity_file) authParts.push(`key:${p.default_identity_file}`);
      if (p.default_proxy_jump) authParts.push(`jump:${p.default_proxy_jump}`);

      const slurmInfo =
        p.default_slurm_partition || p.default_slurm_account || p.form_mode === 'slurm_cluster' || p.category === 'slurm'
          ? `<div class="meta-item"><span class="meta-label">Slurm 默认分区 / 账户</span><code>${esc(p.default_slurm_partition || '(默认)')}</code>${p.default_slurm_account ? ` · <code>${esc(p.default_slurm_account)}</code>` : ''}</div>`
          : '';

      const curMap = getProviderCurrencyMap(pid);
      const { currency: spendCur, bucket } = getPrimaryBucketForCurrency(curMap, defCur);
      const spendSym = currencySymbol(spendCur);
      const limit =
        p.provider_budget_limit !== null && p.provider_budget_limit !== undefined && Number(p.provider_budget_limit) > 0
          ? Number(p.provider_budget_limit)
          : null;

      let budgetHtml = '';
      if (limit !== null) {
        const pct = Math.max(0, (bucket.total_cost / limit) * 100);
        const clampedWidth = Math.min(100, pct);
        const fillCls = pct >= 100 ? 'danger' : pct >= 80 ? 'high' : '';
        const statusCls = pct >= 100 ? 'err' : pct >= 80 ? 'warn' : 'ok';
        budgetHtml = `
          <div class="budget-box">
            <div class="budget-row">
              <span>平台支出 <strong>${spendSym}${bucket.total_cost.toFixed(2)}</strong> / 预算 <strong>${sym}${limit.toFixed(2)}</strong></span>
              <span class="badge ${statusCls}">${pct.toFixed(1)}% · 燃烧率 ${spendSym}${bucket.current_burn_rate_per_hour.toFixed(2)}/h</span>
            </div>
            <div class="bar-track"><div class="bar-fill ${fillCls}" style="width:${clampedWidth}%"></div></div>
          </div>
        `;
      } else {
        budgetHtml = `
          <div class="budget-box">
            <div class="budget-row">
              <span>累计支出: <strong>${esc(formatCurrencyMapShort(curMap, defCur))}</strong></span>
              <span style="color:var(--text-secondary);">燃烧率 ${esc(formatBurnRateShort(curMap, defCur))} · 未设预算上限</span>
            </div>
          </div>
        `;
      }

      return `
        <div class="card provider-card">
          <div>
            <div class="card-header">
              <div class="card-title">
                <span>${esc(p.display_name)}</span>
                <code>${esc(pid)}</code>
                <span class="badge ${p.builtin ? 'info' : 'ok'}">${p.builtin ? '内置预设' : '自定义平台'}</span>
                <span class="badge">${esc(categoryLabel(p.category))}</span>
                <span class="badge">${esc(formModeLabel(p.form_mode))}</span>
                ${nodeCount > 0 ? `<span class="badge ok">${nodeCount} 节点</span>` : ''}
              </div>
            </div>

            <div class="meta-grid">
              <div class="meta-item">
                <span class="meta-label">域名识别 (host_patterns)</span>
                <code>${esc(patterns)}</code>
              </div>
              <div class="meta-item">
                <span class="meta-label">默认工作目录 (workdir)</span>
                <code>${esc(p.default_workdir || '~/workspace')}</code>
              </div>
              <div class="meta-item">
                <span class="meta-label">默认认证 / 用户 / ProxyJump</span>
                <code>${esc(authParts.join(' · '))}</code>
              </div>
              <div class="meta-item">
                <span class="meta-label">默认费率与关机策略</span>
                <code>${sym}${rate}${modeLbl} (${esc(defCur)})</code>${Number(p.default_stopped_storage_hourly_rate || 0) > 0 ? ` · 存盘 ${sym}${Number(p.default_stopped_storage_hourly_rate).toFixed(2)}/h` : ''}${p.default_auto_shutdown_on_idle ? ' · <span class="badge ok">空闲自关机</span>' : ''}
              </div>
              ${slurmInfo}
            </div>

            ${budgetHtml}
          </div>

          <div class="actions">
            <button class="primary" data-action="add-node-for-provider" data-provider="${esc(pid)}">在此平台添加节点</button>
            <button data-action="edit-provider" data-provider="${esc(pid)}">编辑平台模板</button>
            <button data-action="apply-provider" data-provider="${esc(pid)}" ${state.loading ? 'disabled' : ''}>同步至已有节点</button>
            <button class="danger" data-action="remove-provider" data-provider="${esc(pid)}" ${state.loading ? 'disabled' : ''}>删除 / 重置默认</button>
          </div>
        </div>
      `;
    })
    .join('');

  return `${headerActions}${formHtml}<div class="provider-grid">${cardsHtml}</div>`;
}

function formatBreakdownCell(entry: any, fallbackCur = 'CNY'): string {
  const curMap = extractCurrencyMap(entry, fallbackCur);
  const keys = Object.keys(curMap);
  if (!keys.length) return esc(JSON.stringify(entry));
  return keys
    .map((cur) => {
      const b = curMap[cur];
      const sym = currencySymbol(cur);
      return `<strong>${sym}${b.total_cost.toFixed(2)}</strong> <span style="color:var(--text-secondary);font-size:11px;">(有效 ${sym}${b.active_cost.toFixed(2)} · 空转 ${sym}${b.idle_cost.toFixed(2)} · 燃烧率 ${sym}${b.current_burn_rate_per_hour.toFixed(2)}/h · ${b.total_hours.toFixed(2)}h)</span>`;
    })
    .join('<br/>');
}

function renderCostTab(): string {
  const cost = state.data.cost || {};
  const totals = cost.totals_by_currency || {};
  const byProject = cost.by_project || {};
  const byNode = cost.by_node || {};
  const byProvider = cost.by_provider || {};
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

  // Collect all providers that have spend, registered nodes, or configured budget limits
  const nodeCountsByProv: Record<string, number> = {};
  for (const n of state.data.nodes) {
    const pid = n.provider || 'custom';
    nodeCountsByProv[pid] = (nodeCountsByProv[pid] || 0) + 1;
  }
  const providerIdsSet = new Set<string>();
  for (const p of getEffectiveProviders()) {
    if (
      byProvider[p.provider_id] ||
      nodeCountsByProv[p.provider_id] ||
      (p.provider_budget_limit !== null && p.provider_budget_limit !== undefined && Number(p.provider_budget_limit) > 0)
    ) {
      providerIdsSet.add(p.provider_id);
    }
  }
  for (const pid of Object.keys(byProvider)) providerIdsSet.add(pid);
  for (const pid of Object.keys(nodeCountsByProv)) providerIdsSet.add(pid);

  const providerRows = Array.from(providerIdsSet)
    .map((pid) => {
      const prov = getProviderById(pid);
      const dispName = getProviderDisplayName(pid);
      const defCur = (prov?.default_currency || 'CNY').toUpperCase();
      const curMap = getProviderCurrencyMap(pid);
      const { currency: primaryCur, bucket } = getPrimaryBucketForCurrency(curMap, defCur);
      const sym = currencySymbol(primaryCur);
      const limit =
        prov?.provider_budget_limit !== null &&
        prov?.provider_budget_limit !== undefined &&
        Number(prov.provider_budget_limit) > 0
          ? Number(prov.provider_budget_limit)
          : null;

      let budgetCell = `<span style="color:var(--text-tertiary);">未设限额</span>`;
      if (limit !== null) {
        const pct = Math.max(0, (bucket.total_cost / limit) * 100);
        const fillCls = pct >= 100 ? 'danger' : pct >= 80 ? 'high' : '';
        const badgeCls = pct >= 100 ? 'err' : pct >= 80 ? 'warn' : 'ok';
        budgetCell = `
          <div style="min-width:140px;">
            <div style="display:flex;justify-content:space-between;font-size:11px;">
              <span>${sym}${bucket.total_cost.toFixed(2)} / ${currencySymbol(defCur)}${limit.toFixed(2)}</span>
              <span class="badge ${badgeCls}">${pct.toFixed(1)}%</span>
            </div>
            <div class="bar-track"><div class="bar-fill ${fillCls}" style="width:${Math.min(100, pct)}%"></div></div>
          </div>
        `;
      }

      return `
        <tr>
          <td>
            <strong>${esc(dispName)}</strong> <code>(${esc(pid)})</code>
            ${nodeCountsByProv[pid] ? `<span class="badge">${nodeCountsByProv[pid]} 节点</span>` : ''}
          </td>
          <td><strong>${esc(formatCurrencyMapShort(curMap, defCur))}</strong></td>
          <td>${sym}${bucket.active_cost.toFixed(2)} / <span style="color:var(--warn)">${sym}${bucket.idle_cost.toFixed(2)}</span></td>
          <td>${esc(formatBurnRateShort(curMap, defCur))}</td>
          <td>${budgetCell}</td>
        </tr>
      `;
    })
    .join('');

  const projRows = Object.entries(byProject)
    .map(([proj, d]: [string, any]) => `<tr><td><strong>${esc(proj)}</strong></td><td>${formatBreakdownCell(d)}</td></tr>`)
    .join('');

  const nodeRows = Object.entries(byNode)
    .map(([nid, d]: [string, any]) => {
      const nodeObj = state.data.nodes.find((n: any) => n.node_id === nid);
      const provBadge = nodeObj?.provider ? ` <span class="badge info">${esc(nodeObj.provider)}</span>` : '';
      return `<tr><td><code>${esc(nid)}</code>${provBadge}</td><td>${formatBreakdownCell(d, nodeObj?.cost_policy?.currency || 'CNY')}</td></tr>`;
    })
    .join('');

  return `
    ${curCards}
    <div class="card">
      <div class="card-header">
        <div class="card-title">按算力平台 (By Provider) 支出与预算汇总</div>
        <button class="btn-sm" data-action="goto-providers">配置平台预算</button>
      </div>
      ${
        providerRows
          ? `<div class="table-wrap">
              <table>
                <thead><tr><th>算力平台 (Provider)</th><th>累计总支出</th><th>有效训练 / 空转损耗</th><th>实时燃烧率</th><th>平台预算进度</th></tr></thead>
                <tbody>${providerRows}</tbody>
              </table>
            </div>`
          : `<div style="color:var(--text-secondary);font-size:12px;">暂无按算力平台归集的支出数据。</div>`
      }
    </div>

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
      ${projRows ? `<div class="table-wrap"><table><thead><tr><th>Project</th><th>币种支出明细</th></tr></thead><tbody>${projRows}</tbody></table></div>` : ''}
      ${nodeRows ? `<div class="table-wrap"><table style="margin-top:8px;"><thead><tr><th>Node ID</th><th>币种支出明细</th></tr></thead><tbody>${nodeRows}</tbody></table></div>` : ''}
      ${!projRows && !nodeRows ? `<div style="color:var(--text-secondary);font-size:12px;">暂无项目或节点级计费记录。</div>` : ''}
      ${state.csvReport ? `<pre class="log-box" style="margin-top:8px;">${esc(state.csvReport)}</pre>` : ''}
    </div>
  `;
}

// The secret stays out of dashboard snapshots and model context. A late
// response must never reveal it after the user has left the pairing view.
let pairingCode = '';
let pendingReveal: symbol | null = null;

function hidePairingCode() {
  pendingReveal = null;
  pairingCode = '';
}

async function revealPairingCode() {
  const request = Symbol();
  pendingReveal = request;
  render();
  try {
    const result = await app.callServerTool({ name: 'octopus_app_reveal_bridge_token', arguments: {} });
    if (pendingReveal !== request) return;
    const code = result._meta?.['octopus/bridgeToken'];
    if (result.isError || typeof code !== 'string' || !code) throw new Error();
    pairingCode = code;
    state.statusMsg = '';
  } catch {
    if (pendingReveal === request) state.statusMsg = 'Error: 无法读取配对码，请检查插件连接或使用本地命令行。';
  } finally {
    if (pendingReveal === request) {
      pendingReveal = null;
      render();
    }
  }
}

document.addEventListener('visibilitychange', () => {
  feed.refresh();
  if (document.hidden && (pendingReveal || pairingCode)) {
    hidePairingCode();
    render();
  }
});

function renderStorageTab(): string {
  const profiles = state.data.storage_profiles || [];
  const tunnels = state.data.tunnels || [];
  const slurm = state.data.slurm_jobs || [];
  const bridge = state.data.bridge || {};
  const bridgeUrl = bridge.url || 'http://127.0.0.1:27182';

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
          ${pairingCode ? '<button data-action="copy-bridge-token">复制配对码</button>' : ''}
          <button data-action="toggle-bridge-token">${pairingCode ? '隐藏配对码' : pendingReveal ? '取消读取' : '显示配对码'}</button>
        </div>
      </div>
      <div style="font-size:12px;color:var(--text-secondary);">
        在 Chrome / Edge / Arc 安装 <code>browser-extension/</code> 后，填入以下本机回环地址与配对码，即可在 AutoDL / RunPod / Vast.ai 网页内直接识别并一键导入算力实例：<br/>
        Bridge URL: <code>${esc(bridgeUrl)}</code> &nbsp;·&nbsp; Pairing Token: <code style="user-select:all;">${esc(pairingCode || '••••••••')}</code>
      </div>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">WebDAV & 网盘联动配置 (远端算力机直连拉取数据集 / 回传权重)</div></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Profile ID</th><th>类型</th><th>Endpoint / Remote</th><th>默认路径</th></tr></thead>
          <tbody>${profRows}</tbody>
        </table>
      </div>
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
      <div class="table-wrap">
        <table>
          <thead><tr><th>Tunnel ID</th><th>节点</th><th>映射端口</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>${tunRows}</tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">高校 / 实验室 Slurm 作业队列</div></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Job ID</th><th>名称</th><th>分区</th><th>状态</th><th>耗时 / 节点</th></tr></thead>
          <tbody>${slurmRows}</tbody>
        </table>
      </div>
    </div>
  `;
}

function render() {
  const root = document.getElementById('app');
  if (!root) return;

  const message = state.statusMsg && !state.statusMsg.startsWith('Running ')
    ? `<div role="status" class="notice ${state.statusMsg.startsWith('Error:') ? 'error' : ''}">${esc(state.statusMsg.replace(/^Error: /, ''))}</div>` : '';
  const busy = state.loading ? 'disabled' : '';
  if (state.tab === 'new-node' || state.tab === 'new-job') {
    const job = state.tab === 'new-job';
    root.innerHTML = `<main class="creation">
      <button class="ghost back" data-action="back" ${busy}>${icon('back')} 返回</button>
      <h1>${job ? '新建任务' : '新建节点'}</h1>
      ${message}
      ${job ? renderNewJob(state.jobDraft, state.data.nodes, state.loading) : renderDynamicAddNodeForm()}
    </main>`;
    return;
  }
  const tabBody = state.tab === 'jobs' ? renderMonitor(state.data.jobs, feed, esc)
    : state.tab === 'nodes' ? renderNodesTab()
    : state.tab === 'providers' ? renderProvidersTab()
    : state.tab === 'cost' ? renderCostTab() : renderStorageTab();
  const tabs = [['jobs','任务'], ['nodes','节点'], ['cost','费用'], ['providers','平台'], ['storage','工具']];
  const currentLog = root.querySelector?.('#task-log');
  const scrollTop = currentLog?.scrollTop || 0;
  const follow = !currentLog || currentLog.scrollHeight - scrollTop - currentLog.clientHeight < 12;
  const focused = document.activeElement;
  const chartPosition = rememberChart(focused);
  const focusedAction = focused?.getAttribute('data-action');
  const focusedJob = focused?.getAttribute('data-job');

  root.innerHTML = `
    <header class="topbar">
      <div class="brand"><svg class="octo" width="26" height="26" viewBox="0 0 32 32" fill="currentColor" aria-hidden="true">
        <path d="M5 15a11 11 0 0 1 22 0v4c0 3 1.2 4 3 4v4a7 7 0 0 1-7-7v4a5 5 0 0 0 2 4l-3 2c-3-2-4-4-4-8v-1h-4v1c0 4-1 6-4 8l-3-2a5 5 0 0 0 2-4v-4a7 7 0 0 1-7 7v-4c1.8 0 3-1 3-4z"/>
        <circle cx="12" cy="15" r="2" fill="var(--bg-primary)"/><circle cx="20" cy="15" r="2" fill="var(--bg-primary)"/>
      </svg>Octopus</div>
      <div class="actions">
        <button data-action="toggle-add-node" ${busy}>${icon('plus')}新建节点</button>
        <button class="primary" data-action="new-job" ${busy}>${icon('plus')}新建任务</button>
      </div>
    </header>
    <nav class="tabs" aria-label="工作区">
      ${tabs.map(([key,label]) => `<button class="tab ${key === state.tab ? 'active' : ''}" data-tab="${key}" ${key === state.tab ? 'aria-current="page"' : ''}>${label}</button>`).join('')}
    </nav>
    ${message}
    ${state.tab === 'nodes' ? renderKpis() : ''}
    ${renderAlerts()}
    ${tabBody}
  `;
  const log = root.querySelector?.<HTMLElement>('#task-log');
  if (log) log.scrollTop = follow ? log.scrollHeight : scrollTop;
  if (focusedAction) {
    Array.from(root.querySelectorAll('button')).find(button =>
      button.dataset.action === focusedAction && button.getAttribute('data-job') === focusedJob
    )?.focus({ preventScroll: true });
  } else if (focused === currentLog) log?.focus({ preventScroll: true });
  else if (chartPosition) restoreChart(root, chartPosition);
}

function syncFieldChange(el: HTMLElement) {
  const field = el.getAttribute('data-job-field');
  if (field && Object.hasOwn(state.jobDraft, field)) {
    const input = el as HTMLInputElement;
    (state.jobDraft as any)[field] = input.type === 'checkbox' ? input.checked : input.value;
    return;
  }
  const nodeField = el.getAttribute('data-node-field') as keyof NodeFormState | null;
  if (nodeField) {
    state.nodeFormDirty = true;
    if ((el as HTMLInputElement).type === 'checkbox') {
      (state.nodeForm as any)[nodeField] = (el as HTMLInputElement).checked;
    } else {
      (state.nodeForm as any)[nodeField] = (el as HTMLInputElement | HTMLSelectElement).value;
    }
    return;
  }

  const provField = el.getAttribute('data-prov-field') as keyof ProviderFormState | null;
  if (provField) {
    if ((el as HTMLInputElement).type === 'checkbox') {
      (state.providerForm as any)[provField] = (el as HTMLInputElement).checked;
    } else {
      const val = (el as HTMLInputElement | HTMLSelectElement).value;
      (state.providerForm as any)[provField] = val;
      if (!state.providerForm.editingExisting && provField === 'form_mode') {
        if (val === 'rental_password') {
          state.providerForm.default_auth_type = 'password_env';
        } else if (val === 'rental_key') {
          state.providerForm.default_auth_type = 'key';
        } else if (val === 'slurm_cluster') {
          state.providerForm.category = 'slurm';
        }
        render();
      }
    }
  }
}

document.addEventListener('input', (ev) => {
  const el = ev.target as HTMLElement;
  if (!el) return;
  syncFieldChange(el);
});

document.addEventListener('change', (ev) => {
  const el = ev.target as HTMLElement;
  if (!el) return;

  if (el.hasAttribute('data-job-field')) {
    syncFieldChange(el);
    if (el.id === 'job-node') render();
    return;
  }
  if (el.id === 'inp-provider') {
    const newProv = (el as HTMLSelectElement).value;
    state.nodeFormDirty = true;
    applyProviderToNodeForm(newProv, false);
    render();
    return;
  }

  if (el.hasAttribute('data-node-field') || el.hasAttribute('data-prov-field')) {
    syncFieldChange(el);
    return;
  }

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

for (const event of ['pointermove', 'pointerdown', 'pointerout', 'focusout', 'keydown'] as const) {
  document.addEventListener(event, inspectChart);
}

document.addEventListener('click', async (ev) => {
  const target = (ev.target as HTMLElement)?.closest('button');
  if (!target) return;

  const tab = target.getAttribute('data-tab') as TabKey | null;
  if (tab) {
    navigate(tab);
    return;
  }

  const action = target.getAttribute('data-action');
  if (!action) return;

  if (action === 'back') {
    navigate(state.tab === 'new-node' ? nodeReturn : returnTab);
  } else if (action === 'new-job') {
    returnTab = state.tab;
    navigate('new-job');
  } else if (action === 'submit-job') {
    if (state.loading) return;
    try {
      const args = jobArgs(state.jobDraft, state.data.nodes);
      const res = await callTool('octopus_app_launch_job', args);
      if (res && !res.isError && res.structuredContent?.launched_job_id) {
        state.jobDraft = createJobDraft();
        feed.paused = false;
        feed.logId = '';
        navigate('jobs');
      }
    } catch (err) {
      state.statusMsg = 'Error: ' + (err as Error).message;
      render();
    }
  } else if (action === 'toggle-add-node') {
    if (!state.nodeFormDirty) {
      const initialProv = state.providerFilter !== 'all'
        ? state.providerFilter : getEffectiveProviders()[0]?.provider_id || 'autodl';
      applyProviderToNodeForm(initialProv, false);
    }
    nodeReturn = state.tab;
    navigate('new-node');
  } else if (action === 'goto-providers') {
    navigate('providers');
  } else if (action === 'filter-provider') {
    state.providerFilter = target.getAttribute('data-provider') || 'all';
    render();
  } else if (action === 'toggle-provider-group') {
    const pid = target.getAttribute('data-provider') || '';
    if (pid) {
      state.collapsedProviders[pid] = !state.collapsedProviders[pid];
      render();
    }
  } else if (action === 'add-node-for-provider') {
    const pid = target.getAttribute('data-provider') || '';
    if (pid) {
      state.nodeFormDirty = true;
      applyProviderToNodeForm(pid, true);
      nodeReturn = state.tab;
      navigate('new-node');
    }
  } else if (action === 'open-new-provider') {
    state.providerForm = createEmptyProviderForm();
    state.showProviderForm = true;
    state.tab = 'providers';
    render();
  } else if (action === 'close-provider-form') {
    state.showProviderForm = false;
    render();
  } else if (action === 'edit-provider') {
    const pid = target.getAttribute('data-provider') || '';
    const prov = getProviderById(pid);
    if (prov) {
      populateProviderForm(prov);
      state.showProviderForm = true;
      state.tab = 'providers';
      render();
    }
  } else if (action === 'submit-provider-form') {
    const pf = state.providerForm;
    const pid = pf.provider_id.trim();
    const dispName = pf.display_name.trim();
    if (!pid || !dispName) {
      state.statusMsg = 'Error: 请填写平台 ID (provider_id) 与显示名称 (display_name)';
      render();
      return;
    }
    const patterns = pf.host_patterns
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    const rawBudget = pf.provider_budget_limit.trim();
    const budgetLimit = rawBudget !== '' && !Number.isNaN(Number(rawBudget)) ? Number(rawBudget) : undefined;
    const role = pf.form_mode === 'slurm_cluster' || pf.category === 'slurm' ? 'slurm_login' : 'direct';

    const payloadArgs: Record<string, unknown> = {
      provider_id: pid,
      display_name: dispName,
      category: pf.category,
      form_mode: pf.form_mode,
      host_patterns: patterns,
      default_role: role,
      default_user: pf.default_user.trim() || 'root',
      default_port: parseInt(pf.default_port, 10) || 22,
      default_auth_type: pf.default_auth_type,
      default_workdir: pf.default_workdir.trim() || '~/workspace',
      default_slurm_partition: pf.default_slurm_partition.trim(),
      default_slurm_account: pf.default_slurm_account.trim(),
      default_currency: pf.default_currency,
      default_billing_mode: pf.default_billing_mode,
      default_hourly_rate: parseFloat(pf.default_hourly_rate) || 0,
      default_stopped_storage_hourly_rate: parseFloat(pf.default_stopped_storage_hourly_rate) || 0,
      default_auto_shutdown_on_idle: Boolean(pf.default_auto_shutdown_on_idle),
      apply_to_existing_nodes: Boolean(pf.apply_to_existing_nodes),
    };
    if (pf.default_identity_file.trim()) payloadArgs.default_identity_file = pf.default_identity_file.trim();
    if (pf.default_password_env_var.trim()) payloadArgs.default_password_env_var = pf.default_password_env_var.trim();
    if (pf.default_proxy_jump.trim()) payloadArgs.default_proxy_jump = pf.default_proxy_jump.trim();
    if (budgetLimit !== undefined) payloadArgs.provider_budget_limit = budgetLimit;

    const res = await callTool('octopus_app_upsert_provider', payloadArgs);
    if (res && !res.isError) {
      state.showProviderForm = false;
      render();
    }
  } else if (action === 'apply-provider') {
    const pid = target.getAttribute('data-provider') || '';
    if (pid) {
      await callTool('octopus_app_apply_provider', {
        provider_id: pid,
        overwrite_cost: true,
        overwrite_lifecycle: true,
        overwrite_workdir: false,
        overwrite_connection: false,
      });
    }
  } else if (action === 'remove-provider') {
    const pid = target.getAttribute('data-provider') || '';
    if (pid) {
      await callTool('octopus_app_remove_provider', { provider_id: pid });
    }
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
    const nf = state.nodeForm;
    const prov = getProviderById(nf.provider);
    const formMode = prov?.form_mode || 'direct_ssh';

    let sshCommand = nf.ssh_command.trim();
    let host = nf.host.trim();

    if (formMode === 'slurm_cluster') {
      // Single input #inp-host accepts either hostname or full ssh string
      const raw = host || sshCommand;
      if (!raw) {
        state.statusMsg = 'Error: 请填写 Slurm 登录节点 Host 或 SSH 连接串';
        render();
        return;
      }
      if (/^ssh\s+/i.test(raw) || /\s/.test(raw) || raw.includes('@')) {
        sshCommand = /^ssh\s+/i.test(raw) ? raw : `ssh ${raw}`;
        host = '';
      } else {
        host = raw;
        sshCommand = '';
      }
    } else if (formMode === 'rental_password' || formMode === 'rental_key') {
      if (!sshCommand && !host) {
        state.statusMsg = 'Error: 请粘贴平台 SSH 连接串';
        render();
        return;
      }
      if (sshCommand && !/^ssh\s+/i.test(sshCommand) && !/\s/.test(sshCommand) && !sshCommand.includes('@')) {
        host = sshCommand;
        sshCommand = '';
      }
    } else {
      // direct_ssh
      if (!sshCommand && !host) {
        state.statusMsg = 'Error: 请填写 SSH 连接串或主机地址 (Host)';
        render();
        return;
      }
    }

    const rawBudget = nf.budget_limit.trim();
    const budgetLimit = rawBudget !== '' && !Number.isNaN(Number(rawBudget)) ? Number(rawBudget) : undefined;
    const effectiveRole =
      formMode === 'slurm_cluster' ? 'slurm_login' : nf.role || prov?.default_role || 'direct';

    const addArgs: Record<string, unknown> = {
      provider: nf.provider,
      ssh_command: sshCommand,
      host,
      port: parseInt(nf.port, 10) || 22,
      user: nf.user.trim() || 'root',
      role: effectiveRole,
      workdir: nf.workdir.trim() || prov?.default_workdir || '~/workspace',
      hourly_rate: parseFloat(nf.hourly_rate) || 0,
      currency: nf.currency || 'CNY',
      billing_mode: nf.billing_mode || 'per_gpu',
      auto_shutdown_on_idle: Boolean(nf.auto_shutdown_on_idle),
    };
    if (nf.node_id.trim()) addArgs.node_id = nf.node_id.trim();
    if (nf.identity_file.trim()) addArgs.identity_file = nf.identity_file.trim();
    if (nf.password_env_var.trim()) addArgs.password_env_var = nf.password_env_var.trim();
    if (nf.proxy_jump.trim()) addArgs.proxy_jump = nf.proxy_jump.trim();
    if (budgetLimit !== undefined) addArgs.budget_limit = budgetLimit;

    if (state.loading) return;
    const previous = new Set(state.data.nodes.map(n => n.node_id));
    const res = await callTool('octopus_app_add_node', addArgs);
    if (res && !res.isError) {
      const added = state.data.nodes.find(n => !previous.has(n.node_id) && n.role === 'direct');
      state.nodeFormDirty = false;
      state.nodeForm = createDefaultNodeForm();
      if (nodeReturn === 'new-job' && added) state.jobDraft.node_id = added.node_id;
      navigate(nodeReturn === 'new-job' ? 'new-job' : 'nodes');
    }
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
            providers: getEffectiveProviders().map((p: any) => p.provider_id),
            nodes: state.data.nodes.map((n: any) => ({ node_id: n.node_id, provider: n.provider })),
            telemetry: state.data.telemetry,
            cost_totals: state.data.cost?.totals_by_currency,
            cost_by_provider: state.data.cost?.by_provider,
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
  } else if (action.startsWith('plot:') || action.startsWith('device:') || action === 'devices-all') {
    feed.metrics.choose(target.getAttribute('data-job') || '', action);
    render();
  } else if (action === 'pause-monitor') {
    feed.paused = !feed.paused;
    feed.refresh();
    render();
  } else if (action === 'refresh-monitor') {
    feed.refresh(true);
  } else if (action === 'show-history') {
    feed.showHistory = !feed.showHistory;
    render();
  } else if (action === 'tail-job') {
    const id = target.getAttribute('data-job') || '';
    feed.logId = feed.logId === id ? '' : id;
    feed.logText = '';
    feed.logError = false;
    render();
    feed.refresh(true);
  } else if (action === 'stop-job' || action === 'cancel-stop') {
    feed.confirmStop = action === 'stop-job' ? target.getAttribute('data-job') || '' : '';
    render();
  } else if (action === 'confirm-stop') {
    const id = target.getAttribute('data-job');
    if (!id || id !== feed.confirmStop || state.loading) return;
    feed.confirmStop = '';
    feed.invalidate();
    await callTool('octopus_app_job_action', { job_id: id, action: 'stop' });
    feed.refresh();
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
    if (!pairingCode && !pendingReveal) return revealPairingCode();
    hidePairingCode();
    render();
  } else if (action === 'copy-bridge-token' && pairingCode) {
    try {
      await navigator.clipboard.writeText(pairingCode);
      state.statusMsg = '配对码已复制';
    } catch {
      state.statusMsg = '当前环境无法访问剪贴板，请手动复制配对码。';
    }
    render();
  }
});

// Register MCP App lifecycle handlers BEFORE connect()
app.ontoolinput = () => {
  feed.invalidate();
  state.loading = true;
  render();
};

app.ontoolresult = (result: any) => {
  state.loading = false;
  if (result?.structuredContent) {
    mergePayload(result.structuredContent);
  }
  render();
  feed.refresh();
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
    if (!state.data.nodes.length && !state.data.providers.length && !Object.keys(state.data.catalog).length) {
      await callTool('octopus_app_refresh', { probe: false, refresh_jobs: false });
    }
    connected = true;
    feed.refresh();
  } catch {
    state.statusMsg = 'Error: 无法连接 Octopus 服务，请重新打开面板。';
    render();
  }
}

boot();
