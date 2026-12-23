import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

type TabKey = 'nodes' | 'providers' | 'jobs' | 'cost' | 'storage' | 'mcp';
type TransportMode = 'mcp' | 'http';

interface WorkspaceState {
  agent_id: string;
  workspace_mode: 'public' | 'private';
  workspace_id: string;
  include_public: boolean;
  include_foreign: boolean;
}

interface AdvisoryConflict {
  message?: string;
  owner_agent?: string;
  current_agent?: string;
  node_id?: string;
  job_id?: string;
  action?: string;
  retry_tool: string;
  retry_args?: Record<string, unknown>;
}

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
  bridge?: { url?: string; port?: number; token?: string; running?: boolean };
  workspace?: Partial<WorkspaceState>;
  advisory_conflict?: AdvisoryConflict | null;
  mcp_configs?: any;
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
  password: string;
  visibility: 'public' | 'private';
  proxy_jump: string;
  role: string;
  workdir: string;
  hourly_rate: string;
  currency: string;
  billing_mode: string;
  budget_limit: string;
  auto_shutdown_on_idle: boolean;
}

let standaloneAuthToken = '';

function extractAndScrubUrlToken(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    const params = new URLSearchParams(window.location.search);
    const tok = params.get('token');
    if (tok !== null) {
      if (tok.trim()) {
        standaloneAuthToken = tok.trim();
      }
      window.history.replaceState({}, document.title, window.location.pathname);
      return true;
    }
  } catch {
    // Ignore inside restricted sandboxed frames
  }
  return false;
}

const hadUrlToken = extractAndScrubUrlToken();

function detectStandaloneHttpTransport(): boolean {
  if (typeof window === 'undefined') return false;
  const proto = window.location.protocol || '';
  if (proto !== 'http:' && proto !== 'https:') return false;
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get('transport') === 'mcp') return false;
    if (params.get('transport') === 'http' || hadUrlToken) return true;
  } catch {
    // ignore
  }
  try {
    return window.self === window.top;
  } catch {
    return false;
  }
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
    default_auto_shutdown_on_idle: true,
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

function createDefaultWorkspaceState(): WorkspaceState {
  return {
    agent_id: 'default',
    workspace_mode: 'public',
    workspace_id: 'public',
    include_public: true,
    include_foreign: false,
  };
}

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
    password: '',
    visibility: 'public',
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
  transport: TransportMode;
  standaloneTheme: 'dark' | 'light';
  needsHttpToken: boolean;
  httpTokenDraft: string;
  tab: TabKey;
  loading: boolean;
  statusMsg: string;
  copiedMcpId: string;
  workspaceFormDirty: boolean;
  workspaceForm: WorkspaceState;
  showAddNode: boolean;
  nodeFormDirty: boolean;
  nodeForm: NodeFormState;
  providerFilter: string;
  collapsedProviders: Record<string, boolean>;
  showProviderForm: boolean;
  providerForm: ProviderFormState;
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
  transport: detectStandaloneHttpTransport() ? 'http' : 'mcp',
  standaloneTheme: 'dark',
  needsHttpToken: false,
  httpTokenDraft: '',
  tab: 'nodes',
  loading: false,
  statusMsg: '',
  copiedMcpId: '',
  workspaceFormDirty: false,
  workspaceForm: createDefaultWorkspaceState(),
  showAddNode: false,
  nodeFormDirty: false,
  nodeForm: createDefaultNodeForm(),
  providerFilter: 'all',
  collapsedProviders: {},
  showProviderForm: false,
  providerForm: createEmptyProviderForm(),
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
    workspace: createDefaultWorkspaceState(),
    advisory_conflict: null,
    mcp_configs: null,
  },
};

const app = new App({ name: 'Octopus Compute', version: '1.0.0' }, {});
let canMessage = false;
let canContext = false;

function initStandaloneTheme() {
  if (typeof document === 'undefined') return;
  document.documentElement.classList.add('standalone-web');
  let preferred: 'dark' | 'light' = 'dark';
  try {
    const saved = window.localStorage?.getItem('octopus-web-theme');
    if (saved === 'light' || saved === 'dark') {
      preferred = saved;
    } else if (window.matchMedia?.('(prefers-color-scheme: light)').matches) {
      preferred = 'light';
    }
  } catch {
    if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: light)').matches) {
      preferred = 'light';
    }
  }
  state.standaloneTheme = preferred;
  document.documentElement.setAttribute('data-theme', preferred);
}

function toggleStandaloneTheme() {
  const next: 'dark' | 'light' = state.standaloneTheme === 'dark' ? 'light' : 'dark';
  state.standaloneTheme = next;
  document.documentElement.setAttribute('data-theme', next);
  try {
    window.localStorage?.setItem('octopus-web-theme', next);
  } catch {
    // ignore storage errors
  }
  render();
}

function getEffectiveWorkspace(): WorkspaceState {
  const raw = state.data.workspace || {};
  return {
    agent_id: String(raw.agent_id || 'default').trim() || 'default',
    workspace_mode: raw.workspace_mode === 'private' ? 'private' : 'public',
    workspace_id: String(raw.workspace_id || 'default').trim() || 'default',
    include_public: raw.include_public !== undefined ? Boolean(raw.include_public) : true,
    include_foreign: raw.include_foreign !== undefined ? Boolean(raw.include_foreign) : false,
  };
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
    password: resetConnectionInputs ? '' : state.nodeForm.password,
    visibility: resetConnectionInputs
      ? getEffectiveWorkspace().workspace_mode
      : state.nodeForm.visibility || getEffectiveWorkspace().workspace_mode,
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
  if (payload.bridge && typeof payload.bridge === 'object') state.data.bridge = payload.bridge;
  if (payload.workspace && typeof payload.workspace === 'object') {
    state.data.workspace = { ...state.data.workspace, ...payload.workspace };
    if (!state.workspaceFormDirty) {
      state.workspaceForm = getEffectiveWorkspace();
    }
    if (!state.nodeFormDirty) {
      state.nodeForm.visibility = getEffectiveWorkspace().workspace_mode;
    }
  }
  if (payload.mcp_configs !== undefined) {
    state.data.mcp_configs = payload.mcp_configs;
  }
  state.data.advisory_conflict = payload.advisory_conflict || null;
}

function buildStandaloneHeaders(jsonBody = false): Record<string, string> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
  };
  if (jsonBody) {
    headers['Content-Type'] = 'application/json';
  }
  if (standaloneAuthToken) {
    headers['X-Octopus-Token'] = standaloneAuthToken;
  }
  return headers;
}

async function bootstrapStandaloneDashboard() {
  state.loading = true;
  state.statusMsg = 'Connecting to Octopus Web Console...';
  render();
  try {
    const httpRes = await fetch('/api/v1/dashboard', {
      method: 'GET',
      credentials: 'same-origin',
      headers: buildStandaloneHeaders(false),
    });
    const resp: any = await httpRes.json().catch(() => ({}));
    if (httpRes.status === 401 || httpRes.status === 403) {
      state.needsHttpToken = true;
      state.statusMsg = `Error: ${resp?.error || '需要本机 Octopus Pairing Token 授权'}`;
      return;
    }
    state.needsHttpToken = false;
    const dashState = resp?.state && typeof resp.state === 'object' ? resp.state : resp;
    if (dashState && typeof dashState === 'object') {
      mergePayload(dashState);
    }
    if (!httpRes.ok || resp?.ok === false) {
      const errTxt = resp?.error || resp?.detail || resp?.message || `HTTP ${httpRes.status}`;
      state.statusMsg = `Error: ${errTxt}`;
    } else {
      state.statusMsg = '';
    }
  } catch (err: any) {
    state.statusMsg = `Error: ${err?.message || String(err)}`;
  } finally {
    state.loading = false;
    render();
  }
}

async function callTool(name: string, args: Record<string, unknown> = {}) {
  state.loading = true;
  state.statusMsg = `Running ${name}...`;
  render();
  try {
    if (state.transport === 'http') {
      const httpRes = await fetch('/api/v1/action', {
        method: 'POST',
        credentials: 'same-origin',
        headers: buildStandaloneHeaders(true),
        body: JSON.stringify({ tool: name, args }),
      });
      const resp: any = await httpRes.json().catch(() => ({}));
      if (httpRes.status === 401 || httpRes.status === 403) {
        state.needsHttpToken = true;
      } else if (httpRes.ok) {
        state.needsHttpToken = false;
      }
      const nextState =
        resp?.state && typeof resp.state === 'object'
          ? resp.state
          : resp?.structuredContent && typeof resp.structuredContent === 'object'
          ? resp.structuredContent
          : null;
      if (nextState) {
        if (resp?.advisory_conflict && nextState.advisory_conflict === undefined) {
          nextState.advisory_conflict = resp.advisory_conflict;
        }
        mergePayload(nextState);
      } else if (resp?.advisory_conflict !== undefined) {
        state.data.advisory_conflict = resp.advisory_conflict || null;
      }
      const isErr = !httpRes.ok || Boolean(resp?.isError) || resp?.ok === false;
      if (isErr) {
        const errTxt =
          resp?.error ||
          resp?.detail ||
          resp?.message ||
          resp?.content?.[0]?.text ||
          `HTTP ${httpRes.status}`;
        state.statusMsg = `Error: ${errTxt}`;
      } else {
        state.statusMsg = '';
      }
      return {
        isError: isErr,
        structuredContent: {
          ...(nextState || {}),
          ...(typeof resp === 'object' && resp ? resp : {}),
        },
        state: nextState,
      };
    }

    const res: any = await app.callServerTool({ name, arguments: args });
    if (res?.structuredContent) {
      mergePayload(res.structuredContent);
    }
    if (res?.isError) {
      const errTxt = res?.content?.[0]?.text || 'Tool returned an error';
      state.statusMsg = `Error: ${errTxt}`;
    } else {
      state.statusMsg = '';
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

function renderWorkspaceBar(): string {
  const ws = getEffectiveWorkspace();
  const wf = state.workspaceForm;
  const modeBadge =
    ws.workspace_mode === 'private'
      ? `<span class="badge ws-badge-private">🔒 Private 私有空间 (${esc(ws.workspace_id)})</span>`
      : `<span class="badge ws-badge-public">🌐 Public 共享空间</span>`;

  return `
    <div class="workspace-bar">
      <div class="workspace-status">
        ${modeBadge}
        <span class="badge info">Agent: ${esc(ws.agent_id)}</span>
        <button class="btn-sm ${wf.workspace_mode === 'public' ? 'primary' : ''}" data-action="switch-ws-mode" data-mode="public" ${state.loading ? 'disabled' : ''}>Public</button>
        <button class="btn-sm ${wf.workspace_mode === 'private' ? 'primary' : ''}" data-action="switch-ws-mode" data-mode="private" ${state.loading ? 'disabled' : ''}>Private</button>
      </div>
      <div class="workspace-controls">
        <span class="ws-field-inline">
          <span>Agent:</span>
          <input id="ws-agent-id" class="ws-input" data-ws-field="agent_id" placeholder="agent_id" value="${esc(wf.agent_id)}" />
        </span>
        <span class="ws-field-inline">
          <span>空间 ID:</span>
          <input id="ws-workspace-id" class="ws-input" data-ws-field="workspace_id" placeholder="workspace_id" value="${esc(wf.workspace_id)}" />
        </span>
        <label class="checkbox-label ws-toggle">
          <input id="ws-include-public" data-ws-field="include_public" type="checkbox" ${wf.include_public ? 'checked' : ''} />
          <span>包含公共池</span>
        </label>
        <label class="checkbox-label ws-toggle">
          <input id="ws-include-foreign" data-ws-field="include_foreign" type="checkbox" ${wf.include_foreign ? 'checked' : ''} />
          <span>显示全部 Agent</span>
        </label>
        <button class="btn-sm ${state.workspaceFormDirty ? 'primary' : ''}" data-action="apply-workspace" ${state.loading ? 'disabled' : ''}>应用空间</button>
        <button class="btn-sm ${state.tab === 'mcp' ? 'primary' : ''}" data-action="goto-mcp">🔌 跨工具接入 (MCP Config)</button>
      </div>
    </div>
  `;
}

function renderHttpAuthBar(): string {
  if (state.transport !== 'http' || !state.needsHttpToken) return '';
  return `
    <div class="auth-bar">
      <span>🔑 本机 Octopus Web 控制台需要配对令牌 (Pairing Token)：</span>
      <input id="inp-http-token" type="password" placeholder="粘贴 ~/.gemini/octopus_data/bridge_token" value="${esc(state.httpTokenDraft)}" />
      <button class="primary btn-sm" data-action="submit-http-token" ${state.loading ? 'disabled' : ''}>验证连接</button>
    </div>
  `;
}

function renderAdvisoryBanner(): string {
  const ac = state.data.advisory_conflict;
  if (!ac || typeof ac !== 'object') return '';
  const msg =
    ac.message ||
    `目标算力资源当前由其他 Agent (${ac.owner_agent || 'foreign-agent'}) 占用，建议先确认对方无活跃任务后再接管。`;
  return `
    <div class="advisory-banner" role="alert">
      <div class="advisory-content">
        <div class="advisory-title">
          <span>⚠️ 跨 Agent 协作占用提醒</span>
          ${ac.owner_agent ? `<span class="badge warn">占用方 Agent: ${esc(ac.owner_agent)}</span>` : ''}
          ${ac.node_id ? `<code>node: ${esc(ac.node_id)}</code>` : ''}
          ${ac.job_id ? `<code>job: ${esc(ac.job_id)}</code>` : ''}
        </div>
        <div class="advisory-msg">${esc(msg)}</div>
      </div>
      <div class="advisory-actions">
        <button data-action="cancel-advisory" ${state.loading ? 'disabled' : ''}>取消 (尊重对方占用)</button>
        <button class="warn-solid" data-action="force-advisory" ${state.loading ? 'disabled' : ''}>强制接管执行 (force=True)</button>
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
    msgs.push(
      `空转告警 [${esc(a.node_id)}]: GPU 已连续空闲 ${Number(a.idle_minutes).toFixed(1)} 分钟，请及时停止计费或关机！`
    );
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

  const visibilityAndPasswordHtml = `
    <div>
      <label>工作空间可见性 (Visibility)</label>
      <select id="inp-visibility" data-node-field="visibility">
        <option value="public" ${nf.visibility !== 'private' ? 'selected' : ''}>🌐 public (共享空间 · 多工具协同可见)</option>
        <option value="private" ${nf.visibility === 'private' ? 'selected' : ''}>🔒 private (私有空间 · 仅当前空间可见)</option>
      </select>
    </div>
    ${
      state.transport === 'http'
        ? `<div>
            <label>SSH 登录密码 (直写 0600 ~/.env，免终端 · 可选)</label>
            <input id="inp-password" data-node-field="password" type="password" autocomplete="new-password" placeholder="仅写入本机 ~/.env (0600)，不存明文 JSON" value="${esc(nf.password)}" />
          </div>`
        : ''
    }
  `;

  const costFieldsHtml = `
    ${visibilityAndPasswordHtml}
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
        <option value="per_gpu" ${nf.billing_mode === 'per_gpu' ? 'selected' : ''}>每张 GPU·小时 (per_gpu)</option>
        <option value="per_instance" ${nf.billing_mode === 'per_instance' ? 'selected' : ''}>整机·小时 (per_instance)</option>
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
        <span>空闲超时自动关机释放 (Auto-Shutdown on Idle)</span>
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
        <label>节点 ID (可选，留空自动生成)</label>
        <input id="inp-node-id" data-node-field="node_id" placeholder="${esc(nf.provider)}-4090-1" value="${esc(nf.node_id)}" />
      </div>
      <div>
        <label>密码环境变量 (~/.env 中的变量名)</label>
        <input id="inp-pass-env" data-node-field="password_env_var" placeholder="${esc(selectedProv?.default_password_env_var || 'OCTOPUS_SSH_PASS')}" value="${esc(nf.password_env_var)}" />
      </div>
      <div>
        <label>高速工作目录 (Workdir)</label>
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
      ${visibilityAndPasswordHtml}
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

  const patterns = Array.isArray(selectedProv?.host_patterns) && selectedProv.host_patterns.length
    ? `域名识别规则: ${selectedProv.host_patterns.join(', ')}`
    : '自定义连接参数';

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>按平台模板添加算力节点</span>
          <span class="badge info">${esc(formModeLabel(formMode))}</span>
        </div>
        <div class="actions">
          <button class="btn-sm" data-action="goto-providers">配置平台模板</button>
          <button class="btn-sm" data-action="toggle-add-node">收起</button>
        </div>
      </div>
      <div class="form-grid">
        <div style="grid-column: 1 / -1;">
          <label>算力平台 (Provider 模板 — 切换自动填充默认目录、单价与认证方式 · ${esc(patterns)})</label>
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

  const visLabel = n.visibility === 'private' ? '🔒 private' : '🌐 public';
  const visClass = n.visibility === 'private' ? 'warn' : 'ok';
  const ownerBadge = n.owner_agent
    ? `<span class="badge owner-badge">Agent: ${esc(n.owner_agent)}</span>`
    : '';
  const wsBadge =
    n.visibility === 'private' && n.workspace_id
      ? `<span class="badge">空间: ${esc(n.workspace_id)}</span>`
      : '';

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>${esc(n.node_id)}</span>
          <span class="badge info">${esc(n.provider || 'custom')}</span>
          <span class="badge ${visClass}">${visLabel}</span>
          ${wsBadge}
          ${ownerBadge}
          ${n.role === 'slurm_login' ? '<span class="badge">Slurm</span>' : ''}
          ${n.lifecycle?.auto_shutdown_on_idle ? '<span class="badge">空闲自关机</span>' : ''}
          ${reachBadge}
          <span class="badge ${isBilling ? 'warn' : ''}">${sym}${rate}${modeLbl}${isBilling ? ' · 计费中' : ''}</span>
        </div>
        <div class="actions">
          <button data-action="probe-node" data-node="${esc(n.node_id)}">探测 GPU</button>
          <button data-action="toggle-billing" data-node="${esc(n.node_id)}" data-active="${isBilling ? '1' : '0'}">${isBilling ? '结束计费' : '开始计费'}</button>
          ${canContext ? `<button data-action="attach-node" data-node="${esc(n.node_id)}">附加到对话</button>` : ''}
          ${canMessage ? `<button data-action="ask-run" data-node="${esc(n.node_id)}">调度任务</button>` : ''}
          <button class="danger" data-action="shutdown-node" data-node="${esc(n.node_id)}">关机释放</button>
          <button class="danger" data-action="remove-node" data-node="${esc(n.node_id)}">删除节点</button>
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

  const topControls = state.showAddNode
    ? renderDynamicAddNodeForm()
    : `
      <div style="margin-bottom:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <button class="primary" data-action="toggle-add-node">+ 添加 SSH 算力节点</button>
        <button data-action="import-ssh-config">导入 ~/.ssh/config</button>
        <button data-action="goto-providers">管理平台模板 (${getEffectiveProviders().length})</button>
      </div>
    `;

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
      `<div class="empty">暂未注册云算力节点。点击上方「+ 添加 SSH 算力节点」按平台模板快速接入 AutoDL / RunPod / 高校 Slurm 集群，或前往「平台模板」定制专属集群参数。</div>`
    );
  }

  const activeNodeIds = new Set(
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
            <option value="per_gpu" ${pf.default_billing_mode === 'per_gpu' ? 'selected' : ''}>每张 GPU·小时 (per_gpu)</option>
            <option value="per_instance" ${pf.default_billing_mode === 'per_instance' ? 'selected' : ''}>整机·小时 (per_instance)</option>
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
      const jobNode = state.data.nodes.find((n: any) => n.node_id === j.node_id);
      const rawVis = j.visibility || jobNode?.visibility || 'public';
      const visBadge = `<span class="badge ${rawVis === 'private' ? 'warn' : 'ok'}">${rawVis === 'private' ? '🔒 private' : '🌐 public'}</span>`;
      const ownerAgent = j.owner_agent || jobNode?.owner_agent || '';
      const ownerBadge = ownerAgent ? ` <span class="badge owner-badge">Agent: ${esc(ownerAgent)}</span>` : '';
      return `
        <tr>
          <td><code>${esc(j.job_id)}</code><br/><span style="color:var(--text-secondary);font-size:11px;">${esc(j.name)}</span></td>
          <td>${esc(j.node_id)} ${visBadge}${ownerBadge}<br/><span class="badge">${esc(j.backend)} · ${esc(gpus)}</span></td>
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
      <div class="table-wrap">
        <table>
          <thead><tr><th>Job</th><th>节点 & 卡号</th><th>项目 / 实验</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  `;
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

interface McpConfigItem {
  id: string;
  title: string;
  subtitle: string;
  snippet: string;
}

function buildFallbackMcpConfigs(): McpConfigItem[] {
  const ws = getEffectiveWorkspace();
  const wsMode = ws.workspace_mode;
  const wsId = ws.workspace_id || 'default';
  const bridgeUrl = state.data.bridge?.url || `http://127.0.0.1:${state.data.bridge?.port || 27182}`;

  const makeJsonSnippet = (agentId: string) =>
    JSON.stringify(
      {
        mcpServers: {
          octopus: {
            command: 'octopus-mcp',
            args: [],
            env: {
              OCTOPUS_AGENT_ID: agentId,
              OCTOPUS_WORKSPACE_MODE: wsMode,
              ...(wsMode === 'private' ? { OCTOPUS_WORKSPACE_ID: wsId } : {}),
            },
          },
        },
      },
      null,
      2
    );

  const codexEnvExtra = wsMode === 'private' ? `, OCTOPUS_WORKSPACE_ID = "${wsId}"` : '';

  return [
    {
      id: 'openai_codex',
      title: 'OpenAI Codex / GPT',
      subtitle: '~/.codex/config.toml 或 codex mcp add CLI',
      snippet: `# 方式 A: Codex CLI 一键接入\ncodex mcp add octopus --env OCTOPUS_AGENT_ID=codex --env OCTOPUS_WORKSPACE_MODE=${wsMode} -- octopus-mcp\n\n# 方式 B: ~/.codex/config.toml\n[mcp_servers.octopus]\ncommand = "octopus-mcp"\nargs = []\nenv = { OCTOPUS_AGENT_ID = "codex", OCTOPUS_WORKSPACE_MODE = "${wsMode}"${codexEnvExtra} }`,
    },
    {
      id: 'claude_code',
      title: 'Claude Code',
      subtitle: 'claude mcp add CLI 或项目级 .mcp.json',
      snippet: `# 方式 A: Claude Code CLI 一键注册\nclaude mcp add octopus -e OCTOPUS_AGENT_ID=claude-code -e OCTOPUS_WORKSPACE_MODE=${wsMode} -- octopus-mcp\n\n# 方式 B: .mcp.json\n${makeJsonSnippet('claude-code')}`,
    },
    {
      id: 'cursor',
      title: 'Cursor',
      subtitle: '~/.cursor/mcp.json 或 .cursor/mcp.json',
      snippet: makeJsonSnippet('cursor'),
    },
    {
      id: 'antigravity',
      title: 'Antigravity',
      subtitle: 'mcp_config.json (原生支持侧边栏 MCP App 可视化面板)',
      snippet: makeJsonSnippet('antigravity'),
    },
    {
      id: 'standalone_cli',
      title: 'Standalone Web CLI (独立浏览器控制台)',
      subtitle: '零 AI 客户端依赖 · 任意浏览器直连本机 127.0.0.1 管理算力与账单',
      snippet: `# 启动独立本地 Web 控制台 (自动打开默认浏览器并绑定安全回环令牌)\n./bin/octopus-web --open --port ${state.data.bridge?.port || 27182}\n\n# 或直接访问当前本地桥接 Web 地址:\n${bridgeUrl}/`,
    },
  ];
}

function getNormalizedMcpConfigs(): McpConfigItem[] {
  const raw = state.data.mcp_configs;
  const fallbacks = buildFallbackMcpConfigs();
  if (!raw) return fallbacks;

  if (Array.isArray(raw) && raw.length > 0) {
    return raw.map((entry: any, idx: number) => {
      const snippet =
        typeof entry === 'string'
          ? entry
          : typeof (entry?.snippet ?? entry?.config ?? entry?.code ?? entry?.command ?? entry?.content) === 'string'
          ? String(entry.snippet ?? entry.config ?? entry.code ?? entry.command ?? entry.content)
          : JSON.stringify(entry?.config ?? entry?.snippet ?? entry, null, 2);
      return {
        id: String(entry?.id || entry?.key || `mcp-${idx}`),
        title: String(entry?.title || entry?.name || entry?.label || `MCP Client #${idx + 1}`),
        subtitle: String(entry?.subtitle || entry?.path || entry?.filename || entry?.description || ''),
        snippet,
      };
    });
  }

  if (typeof raw === 'object') {
    const keyMeta: Record<string, { title: string; subtitle: string }> = {
      codex: { title: 'OpenAI Codex / GPT', subtitle: '~/.codex/config.toml 或 codex mcp add' },
      openai_codex: { title: 'OpenAI Codex / GPT', subtitle: '~/.codex/config.toml 或 codex mcp add' },
      openai: { title: 'OpenAI Codex / GPT', subtitle: '~/.codex/config.toml 或 codex mcp add' },
      claude: { title: 'Claude Code', subtitle: 'claude mcp add 或 .mcp.json' },
      claude_code: { title: 'Claude Code', subtitle: 'claude mcp add 或 .mcp.json' },
      cursor: { title: 'Cursor', subtitle: '~/.cursor/mcp.json' },
      antigravity: { title: 'Antigravity', subtitle: 'mcp_config.json' },
      standalone: { title: 'Standalone Web CLI', subtitle: '本地独立 Web 控制台 CLI' },
      standalone_web: { title: 'Standalone Web CLI', subtitle: '本地独立 Web 控制台 CLI' },
      standalone_cli: { title: 'Standalone Web CLI', subtitle: '本地独立 Web 控制台 CLI' },
      web_cli: { title: 'Standalone Web CLI', subtitle: '本地独立 Web 控制台 CLI' },
      cli_web: { title: 'Standalone Web CLI', subtitle: '本地独立 Web 控制台 CLI (./bin/octopus-web)' },
      cli: { title: 'Standalone Web CLI', subtitle: '本地独立 Web 控制台 CLI' },
    };
    const entries = Object.entries(raw);
    if (entries.length > 0) {
      return entries.map(([k, val]: [string, any]) => {
        const meta = keyMeta[k.toLowerCase()] || { title: k, subtitle: '' };
        let snippet = '';
        let title = meta.title;
        let subtitle = meta.subtitle;
        if (typeof val === 'string') {
          snippet = val;
        } else if (val && typeof val === 'object') {
          if (val.title || val.label || val.name) title = String(val.title || val.label || val.name);
          if (val.subtitle || val.path || val.description) {
            subtitle = String(val.subtitle || val.path || val.description);
          }
          const inner = val.snippet ?? val.config ?? val.code ?? val.command ?? val.content;
          if (typeof inner === 'string') {
            snippet = inner;
          } else if (inner !== undefined) {
            snippet = JSON.stringify(inner, null, 2);
          } else {
            snippet = JSON.stringify(val, null, 2);
          }
        } else {
          snippet = String(val ?? '');
        }
        return { id: k, title, subtitle, snippet };
      });
    }
  }

  return fallbacks;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall back to execCommand in sandboxed iframes
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

function renderMcpTab(): string {
  const ws = getEffectiveWorkspace();
  const items = getNormalizedMcpConfigs();
  const cards = items
    .map((item) => {
      const copied = state.copiedMcpId === item.id;
      return `
        <div class="card mcp-card">
          <div>
            <div class="card-header">
              <div class="card-title">
                <span>${esc(item.title)}</span>
              </div>
              <button class="${copied ? 'primary' : ''} btn-sm" data-action="copy-mcp-config" data-mcp-id="${esc(item.id)}">
                ${copied ? '✅ 已复制' : '📋 一键复制'}
              </button>
            </div>
            ${item.subtitle ? `<div style="font-size:11.5px;color:var(--text-secondary);">${esc(item.subtitle)}</div>` : ''}
            <pre class="log-box mcp-code">${esc(item.snippet)}</pre>
          </div>
        </div>
      `;
    })
    .join('');

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>🔌 跨 AI 工具中立接入配置生成器 (Host-Neutral MCP & Web Console)</span>
          <span class="badge info">当前空间: ${ws.workspace_mode === 'private' ? `private (${esc(ws.workspace_id)})` : 'public'}</span>
        </div>
      </div>
      <div style="font-size:12px;color:var(--text-secondary);">
        Octopus 采用平台中立架构：可同时接入 <strong>OpenAI Codex / GPT</strong>、<strong>Claude Code</strong>、<strong>Cursor</strong>、<strong>Antigravity</strong> 或作为<strong>独立浏览器 Web 控制台</strong>运行。多个工具共享同一本机算力注册表与实时防空转账本，并通过上方 <code>Public 共享空间</code> / <code>Private 私有空间</code> 与跨 Agent 礼貌接管护栏协同工作。
      </div>
    </div>
    <div class="mcp-grid">${cards}</div>
  `;
}

function render() {
  const root = document.getElementById('app');
  if (!root) return;

  const tabBody =
    state.tab === 'nodes'
      ? renderNodesTab()
      : state.tab === 'providers'
      ? renderProvidersTab()
      : state.tab === 'jobs'
      ? renderJobsTab()
      : state.tab === 'cost'
      ? renderCostTab()
      : state.tab === 'mcp'
      ? renderMcpTab()
      : renderStorageTab();

  const transportBadge =
    state.transport === 'http'
      ? `<span class="badge ok">🌐 Standalone Web</span>`
      : '';
  const themeBtn =
    state.transport === 'http'
      ? `<button class="btn-sm" data-action="toggle-theme" title="切换深色/浅色外观">${state.standaloneTheme === 'dark' ? '☀️ 浅色' : '🌙 深色'}</button>`
      : '';

  root.innerHTML = `
    <div class="topbar">
      <div class="brand">
        <span class="brand-dot"></span>
        <span>Octopus Cloud Compute</span>
        ${transportBadge}
        ${state.statusMsg ? `<span class="badge ${state.statusMsg.startsWith('Error:') ? 'err' : 'info'}">${esc(state.statusMsg)}</span>` : ''}
      </div>
      <div class="actions">
        ${themeBtn}
        <button class="primary" data-action="probe-fleet" ${state.loading ? 'disabled' : ''}>探测全集群 GPU</button>
        <button data-action="refresh-all" ${state.loading ? 'disabled' : ''}>刷新面板</button>
        ${canContext ? `<button data-action="attach-fleet">附加算力摘要到对话</button>` : ''}
      </div>
    </div>
    ${renderHttpAuthBar()}
    ${renderWorkspaceBar()}
    ${renderAdvisoryBanner()}
    ${renderKpis()}
    ${renderAlerts()}
    <div class="tabs">
      <button class="tab ${state.tab === 'nodes' ? 'active' : ''}" data-tab="nodes">算力节点 & GPU (${state.data.nodes.length})</button>
      <button class="tab ${state.tab === 'providers' ? 'active' : ''}" data-tab="providers">平台模板 (${getEffectiveProviders().length})</button>
      <button class="tab ${state.tab === 'jobs' ? 'active' : ''}" data-tab="jobs">后台作业 (${state.data.jobs.length})</button>
      <button class="tab ${state.tab === 'cost' ? 'active' : ''}" data-tab="cost">成本核算</button>
      <button class="tab ${state.tab === 'storage' ? 'active' : ''}" data-tab="storage">Slurm / 网盘 / 隧道</button>
      <button class="tab ${state.tab === 'mcp' ? 'active' : ''}" data-tab="mcp">🔌 跨工具接入 (MCP Config)</button>
    </div>
    <div>${tabBody}</div>
  `;
}

async function submitWorkspaceUpdate(overrides: Partial<WorkspaceState> = {}) {
  const wf: WorkspaceState = {
    ...state.workspaceForm,
    ...overrides,
  };
  const nextAgent = wf.agent_id.trim() || 'default';
  const nextMode: 'public' | 'private' = wf.workspace_mode === 'private' ? 'private' : 'public';
  const rawWsId = wf.workspace_id.trim();
  const nextWsId =
    rawWsId ||
    (nextMode === 'public' ? 'public' : nextAgent !== 'default' ? nextAgent : 'private');
  state.workspaceForm = {
    agent_id: nextAgent,
    workspace_mode: nextMode,
    workspace_id: nextWsId,
    include_public: Boolean(wf.include_public),
    include_foreign: Boolean(wf.include_foreign),
  };
  state.workspaceFormDirty = false;
  await callTool('octopus_app_set_workspace', {
    agent_id: state.workspaceForm.agent_id,
    workspace_mode: state.workspaceForm.workspace_mode,
    workspace_id: state.workspaceForm.workspace_id,
    include_public: state.workspaceForm.include_public,
    include_foreign: state.workspaceForm.include_foreign,
  });
}

function syncFieldChange(el: HTMLElement) {
  if (el.id === 'inp-http-token') {
    state.httpTokenDraft = (el as HTMLInputElement).value;
    return;
  }

  const wsField = el.getAttribute('data-ws-field') as keyof WorkspaceState | null;
  if (wsField) {
    state.workspaceFormDirty = true;
    if ((el as HTMLInputElement).type === 'checkbox') {
      (state.workspaceForm as any)[wsField] = (el as HTMLInputElement).checked;
    } else {
      (state.workspaceForm as any)[wsField] = (el as HTMLInputElement | HTMLSelectElement).value;
    }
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

document.addEventListener('keydown', async (ev) => {
  const el = ev.target as HTMLElement;
  if (!el || ev.key !== 'Enter') return;
  if (el.hasAttribute('data-ws-field')) {
    ev.preventDefault();
    syncFieldChange(el);
    await submitWorkspaceUpdate();
  } else if (el.id === 'inp-http-token') {
    ev.preventDefault();
    if (state.httpTokenDraft.trim()) {
      standaloneAuthToken = state.httpTokenDraft.trim();
      state.httpTokenDraft = '';
      await bootstrapStandaloneDashboard();
    }
  }
});

document.addEventListener('change', async (ev) => {
  const el = ev.target as HTMLElement;
  if (!el) return;

  if (el.hasAttribute('data-ws-field')) {
    syncFieldChange(el);
    if ((el as HTMLInputElement).type === 'checkbox') {
      await submitWorkspaceUpdate();
    } else {
      render();
    }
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

document.addEventListener('click', async (ev) => {
  const target = (ev.target as HTMLElement)?.closest('button');
  if (!target) return;

  const tab = target.getAttribute('data-tab') as TabKey | null;
  if (tab) {
    state.tab = tab;
    render();
    return;
  }

  const action = target.getAttribute('data-action');
  if (!action) return;

  if (action === 'toggle-theme') {
    toggleStandaloneTheme();
    return;
  } else if (action === 'submit-http-token') {
    const tok = state.httpTokenDraft.trim();
    if (tok) {
      standaloneAuthToken = tok;
      state.httpTokenDraft = '';
      await bootstrapStandaloneDashboard();
    }
    return;
  } else if (action === 'switch-ws-mode') {
    const nextMode = target.getAttribute('data-mode') === 'private' ? 'private' : 'public';
    const currentWs = state.workspaceForm.workspace_id.trim();
    const autoResetWs =
      nextMode === 'public'
        ? currentWs === '' || currentWs === 'private' || currentWs === state.workspaceForm.agent_id
          ? 'public'
          : currentWs
        : currentWs === '' || currentWs === 'public' || currentWs === 'default'
        ? ''
        : currentWs;
    await submitWorkspaceUpdate({ workspace_mode: nextMode, workspace_id: autoResetWs });
    return;
  } else if (action === 'apply-workspace') {
    await submitWorkspaceUpdate();
    return;
  } else if (action === 'goto-mcp') {
    state.tab = 'mcp';
    render();
    return;
  } else if (action === 'copy-mcp-config') {
    const mcpId = target.getAttribute('data-mcp-id') || '';
    const found = getNormalizedMcpConfigs().find((item) => item.id === mcpId);
    if (found) {
      const ok = await copyTextToClipboard(found.snippet);
      if (ok) {
        state.copiedMcpId = mcpId;
        state.statusMsg = `已复制 ${found.title} 接入配置`;
        render();
      }
    }
    return;
  } else if (action === 'cancel-advisory') {
    state.data.advisory_conflict = null;
    state.statusMsg = '已取消操作（尊重对方 Agent 占用）';
    render();
    return;
  } else if (action === 'force-advisory') {
    const conflict = state.data.advisory_conflict;
    state.data.advisory_conflict = null;
    if (conflict?.retry_tool) {
      await callTool(conflict.retry_tool, {
        ...(conflict.retry_args || {}),
        force: true,
      });
    } else {
      render();
    }
    return;
  }

  if (action === 'toggle-add-node') {
    state.showAddNode = !state.showAddNode;
    if (state.showAddNode && !state.nodeFormDirty) {
      const initialProv =
        state.providerFilter !== 'all'
          ? state.providerFilter
          : getEffectiveProviders()[0]?.provider_id || 'autodl';
      applyProviderToNodeForm(initialProv, false);
    }
    render();
  } else if (action === 'goto-providers') {
    state.tab = 'providers';
    render();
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
      state.tab = 'nodes';
      state.showAddNode = true;
      render();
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
      visibility: nf.visibility === 'private' ? 'private' : 'public',
    };
    if (nf.node_id.trim()) addArgs.node_id = nf.node_id.trim();
    if (nf.identity_file.trim()) addArgs.identity_file = nf.identity_file.trim();
    if (nf.password_env_var.trim()) addArgs.password_env_var = nf.password_env_var.trim();
    if (state.transport === 'http' && nf.password) {
      addArgs.password = nf.password;
    }
    if (nf.proxy_jump.trim()) addArgs.proxy_jump = nf.proxy_jump.trim();
    if (budgetLimit !== undefined) addArgs.budget_limit = budgetLimit;

    // Immediately scrub write-only password from memory state
    state.nodeForm.password = '';

    const res = await callTool('octopus_app_add_node', addArgs);
    if (res && !res.isError) {
      state.showAddNode = false;
      state.nodeForm.ssh_command = '';
      state.nodeForm.host = '';
      state.nodeForm.node_id = '';
      render();
    }
  } else if (action === 'toggle-billing') {
    const nodeId = target.getAttribute('data-node') || '';
    const isActive = target.getAttribute('data-active') === '1';
    await callTool('octopus_app_toggle_billing', { node_id: nodeId, active: !isActive });
  } else if (action === 'shutdown-node') {
    const nodeId = target.getAttribute('data-node') || '';
    await callTool('octopus_app_shutdown_node', { node_id: nodeId });
  } else if (action === 'remove-node') {
    const nodeId = target.getAttribute('data-node') || '';
    await callTool('octopus_app_remove_node', { node_id: nodeId, force: false });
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
  if (state.transport === 'http') {
    initStandaloneTheme();
    render();
    await bootstrapStandaloneDashboard();
    return;
  }

  render();
  const isHttpOrigin =
    typeof window !== 'undefined' &&
    (window.location.protocol === 'http:' || window.location.protocol === 'https:');

  try {
    if (isHttpOrigin) {
      // When loaded inside an iframe over http(s) (e.g., IDE Simple Browser vs MCP App host),
      // race MCP postMessage handshake against a short fallback to Standalone HTTP mode.
      const connected = await Promise.race([
        app.connect().then(() => true),
        new Promise<boolean>((resolve) => setTimeout(() => resolve(false), 800)),
      ]);
      if (!connected) {
        state.transport = 'http';
        initStandaloneTheme();
        render();
        await bootstrapStandaloneDashboard();
        return;
      }
    } else {
      await app.connect();
    }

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
      await callTool('octopus_app_refresh', { probe: false });
    }
  } catch {
    if (isHttpOrigin) {
      state.transport = 'http';
      initStandaloneTheme();
      render();
      await bootstrapStandaloneDashboard();
      return;
    }
    render();
  }
}

boot();
