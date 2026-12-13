/**
 * Pure ES module for detecting and parsing cloud GPU SSH commands,
 * provider defaults, pricing, and GPU hardware hints from console pages.
 */

const VALUE_SSH_FLAGS = new Set([
  "-p",
  "-i",
  "-J",
  "-L",
  "-R",
  "-D",
  "-o",
  "-l",
  "-F",
  "-W",
  "-b",
  "-c",
  "-E",
  "-e",
  "-I",
  "-m",
  "-O",
  "-Q",
  "-S",
  "-w",
]);

const BOOLEAN_SSH_FLAG_RE = /^-[46AaCfGgKkMNnqsTtVvXxY]+$/;
const ATTACHED_FLAG_RE = /^-(p|i|J|L|R|D|o|l|F)(.+)$/;
const HOSTNAME_RE =
  /^(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*|\[[0-9a-fA-F:]+\])$/;
const USER_RE = /^[A-Za-z0-9._-]+$/;
const PRIVATE_IPV4_RE =
  /^(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|127\.\d{1,3}\.\d{1,3}\.\d{1,3})$/;

const GPU_CORE_PATTERN =
  "(?:RTX\\s*(?:PRO\\s*)?\\d{4}(?:\\s*(?:Ti|SUPER|Ada)|D)?|RTX\\s*A\\d{4}|(?:A800|H800|A100|H100|H200|B200|B100|H20|L40S?|L20|L4|T4|V100S?|P100|A40|A30|A16|A10G?)(?:-(?:SXM\\d?|PCIE|NVL))?(?:-\\d+G(?:B)?)?)(?:\\s+\\d+\\s*GB)?";

const GPU_MODEL_FIRST_RE = new RegExp(
  `(?:NVIDIA\\s+)?(?:GeForce\\s+|Tesla\\s+)?(${GPU_CORE_PATTERN})\\s*[*xX×]\\s*(\\d+)`,
  "i"
);
const GPU_COUNT_FIRST_RE = new RegExp(
  `(\\d+)\\s*[*xX×]\\s*(?:NVIDIA\\s+)?(?:GeForce\\s+|Tesla\\s+)?(${GPU_CORE_PATTERN})`,
  "i"
);
const GPU_SOLO_RE = new RegExp(
  `\\b(?:NVIDIA\\s+)?(?:GeForce\\s+|Tesla\\s+)?(${GPU_CORE_PATTERN})\\b`,
  "i"
);

function cleanToken(raw) {
  return raw.replace(/^["'`(]+/, "").replace(/[,;)"'`]+$/, "");
}

function isAsciiToken(token) {
  return /^[\x21-\x7E]+$/.test(token);
}

function parseDestinationToken(rawToken) {
  const token = cleanToken(rawToken);
  if (!token || token.startsWith("-") || !isAsciiToken(token)) {
    return null;
  }
  if (/[$¥￥|&;<>()]/.test(token)) {
    return null;
  }

  const atIndex = token.indexOf("@");
  if (atIndex !== -1) {
    if (token.indexOf("@", atIndex + 1) !== -1) {
      return null;
    }
    const user = token.slice(0, atIndex);
    const host = token.slice(atIndex + 1);
    if (!USER_RE.test(user) || !HOSTNAME_RE.test(host)) {
      return null;
    }
    return { user, host, token };
  }

  if (!HOSTNAME_RE.test(token)) {
    return null;
  }
  // Require FQDN, IPv4, IPv6, or localhost when user@ is omitted to avoid prose false positives.
  if (token !== "localhost" && !token.includes(".") && !token.startsWith("[")) {
    return null;
  }
  return { user: null, host: token, token };
}

/**
 * Parse a single SSH command from a line or snippet.
 */
export function parseSshCommand(rawText) {
  if (!rawText || typeof rawText !== "string") {
    return null;
  }
  const matches = findSshCommandsInText(rawText);
  return matches.length > 0 ? matches[0].parsed : null;
}

/**
 * Scan arbitrary multi-line text for valid OpenSSH commands.
 */
export function findSshCommandsInText(text) {
  if (!text || typeof text !== "string") {
    return [];
  }

  const results = [];
  const lines = text.split(/\r?\n/);
  let offset = 0;

  for (const line of lines) {
    const sshRegex = /(?:^|[\s"'`([:;])(ssh)(?=\s+)/g;
    let match;
    while ((match = sshRegex.exec(line)) !== null) {
      const sshStartInLine = match.index + match[0].length - match[1].length;
      const tail = line.slice(sshStartInLine);
      const rawTokens = tail.split(/\s+/).filter(Boolean);
      if (rawTokens.length < 2) {
        continue;
      }

      const consumed = ["ssh"];
      let user = null;
      let explicitUser = null;
      let host = null;
      let port = 22;
      let identityFile = null;
      let proxyJump = null;
      const localForwards = [];

      let i = 1;
      while (i < rawTokens.length) {
        const rawTok = rawTokens[i];
        const tok = i === 1 ? rawTok : rawTok;

        if (VALUE_SSH_FLAGS.has(tok)) {
          if (i + 1 >= rawTokens.length) {
            break;
          }
          const val = cleanToken(rawTokens[i + 1]);
          if (!val || !isAsciiToken(val)) {
            break;
          }
          if (tok === "-p") {
            const parsedPort = Number.parseInt(val, 10);
            if (!Number.isInteger(parsedPort) || parsedPort <= 0 || parsedPort > 65535) {
              break;
            }
            port = parsedPort;
          } else if (tok === "-i") {
            identityFile = val;
          } else if (tok === "-J") {
            proxyJump = val;
          } else if (tok === "-L") {
            localForwards.push(val);
          } else if (tok === "-l") {
            explicitUser = val;
          }
          consumed.push(tok, val);
          i += 2;
          continue;
        }

        const attached = tok.match(ATTACHED_FLAG_RE);
        if (attached) {
          const flag = `-${attached[1]}`;
          const val = cleanToken(attached[2]);
          if (!val || !isAsciiToken(val)) {
            break;
          }
          if (flag === "-p") {
            const parsedPort = Number.parseInt(val, 10);
            if (!Number.isInteger(parsedPort) || parsedPort <= 0 || parsedPort > 65535) {
              break;
            }
            port = parsedPort;
          } else if (flag === "-i") {
            identityFile = val;
          } else if (flag === "-J") {
            proxyJump = val;
          } else if (flag === "-L") {
            localForwards.push(val);
          } else if (flag === "-l") {
            explicitUser = val;
          }
          consumed.push(`${flag}${val}`);
          i += 1;
          continue;
        }

        if (BOOLEAN_SSH_FLAG_RE.test(tok)) {
          consumed.push(tok);
          i += 1;
          continue;
        }

        if (!host) {
          const dest = parseDestinationToken(tok);
          if (dest) {
            user = dest.user;
            host = dest.host;
            consumed.push(dest.token);
            i += 1;
            continue;
          }
        }

        // Stop at the first non-SSH token (e.g., "复制", "($2.89/hr)", "|").
        break;
      }

      if (host) {
        const finalUser = user || explicitUser || "root";
        const sshCommand = consumed.join(" ");
        results.push({
          lineIndex: results.length,
          startIndex: offset + sshStartInLine,
          endIndex: offset + sshStartInLine + sshCommand.length,
          parsed: {
            sshCommand,
            user: finalUser,
            host,
            port,
            identityFile,
            proxyJump,
            localForwards,
          },
        });
      }
    }
    offset += line.length + 1;
  }

  return results;
}

/**
 * Extract hourly rate and currency (CNY or USD) from nearby text.
 */
export function extractPrice(text) {
  if (!text || typeof text !== "string") {
    return null;
  }

  const patterns = [
    {
      re: /[¥￥]\s*(\d+(?:\.\d+)?)\s*\/\s*(?:小时|时|hr|hour|h)\b/i,
      // Note: \b after Chinese characters doesn't match in JS regex! Avoid \b after CJK!
      currency: "CNY",
    },
  ];
  void patterns;

  const cnySymbolRe = /[¥￥]\s*(\d+(?:\.\d+)?)\s*\/\s*(?:小时|时|(?:hr|hour|h)(?![A-Za-z]))/i;
  const cnyWordRe = /(\d+(?:\.\d+)?)\s*(?:元|CNY|RMB)\s*\/\s*(?:小时|时|(?:hr|hour|h)(?![A-Za-z]))/i;
  const usdSymbolRe = /\$\s*(\d+(?:\.\d+)?)\s*\/\s*(?:(?:hr|hour|h)(?![A-Za-z])|小时|时)/i;
  const usdWordRe = /(\d+(?:\.\d+)?)\s*(?:\$|USD)\s*\/\s*(?:(?:hr|hour|h)(?![A-Za-z])|小时|时)/i;

  let m = text.match(cnySymbolRe) || text.match(cnyWordRe);
  if (m) {
    return { rate: Number.parseFloat(m[1]), currency: "CNY" };
  }

  m = text.match(usdSymbolRe) || text.match(usdWordRe);
  if (m) {
    return { rate: Number.parseFloat(m[1]), currency: "USD" };
  }

  return null;
}

/**
 * Extract GPU model name and count from nearby text.
 */
export function extractGpuInfo(text) {
  if (!text || typeof text !== "string") {
    return null;
  }

  let m = text.match(GPU_MODEL_FIRST_RE);
  if (m) {
    return {
      gpuModel: normalizeGpuModel(m[1]),
      gpuCount: Number.parseInt(m[2], 10),
    };
  }

  m = text.match(GPU_COUNT_FIRST_RE);
  if (m) {
    return {
      gpuModel: normalizeGpuModel(m[2]),
      gpuCount: Number.parseInt(m[1], 10),
    };
  }

  m = text.match(GPU_SOLO_RE);
  if (m) {
    return {
      gpuModel: normalizeGpuModel(m[1]),
      gpuCount: 1,
    };
  }

  return null;
}

function normalizeGpuModel(raw) {
  return raw.trim().replace(/\s+/g, " ");
}

/**
 * Identify cloud provider from parsed SSH host, page URL, and nearby text.
 */
export function detectProvider(parsedSsh, { pageUrl = "", contextText = "" } = {}) {
  const host = (parsedSsh?.host || "").toLowerCase();
  const url = (pageUrl || "").toLowerCase();
  const ctx = (contextText || "").toLowerCase();

  // 1. Deterministic SSH hostname suffix match
  if (host.endsWith(".seetacloud.com") || host.endsWith(".autodl.com") || host.endsWith(".autodl.pro")) {
    return "autodl";
  }
  if (host.endsWith(".runpod.io")) {
    return "runpod";
  }
  if (host.endsWith(".vast.ai")) {
    return "vastai";
  }
  if (host.endsWith(".featurize.cn")) {
    return "featurize";
  }
  if (host.endsWith(".matpool.com")) {
    return "matpool";
  }
  if (host.endsWith(".lambdalabs.com") || host.endsWith(".lambda.ai")) {
    return "lambda";
  }

  // Private RFC1918 / loopback or ProxyJump hosts are custom/cluster SSH targets
  if (PRIVATE_IPV4_RE.test(host) || parsedSsh?.proxyJump) {
    return "custom";
  }

  // 2. Context / Page URL fallback for providers that expose direct public IPs (RunPod, Lambda, etc.)
  if (url.includes("runpod.io") || ctx.includes("runpod")) {
    return "runpod";
  }
  if (url.includes("vast.ai") || ctx.includes("vast.ai")) {
    return "vastai";
  }
  if (url.includes("lambdalabs.com") || url.includes("lambda.ai") || ctx.includes("lambda")) {
    return "lambda";
  }
  if (url.includes("featurize.cn") || ctx.includes("featurize")) {
    return "featurize";
  }
  if (url.includes("matpool.com") || ctx.includes("matpool")) {
    return "matpool";
  }
  if (url.includes("autodl.com") || url.includes("seetacloud.com")) {
    return "autodl";
  }

  return "custom";
}

/**
 * Default working directory per cloud GPU provider.
 */
export function defaultWorkdirForProvider(provider) {
  switch (provider) {
    case "autodl":
      return "/root/autodl-tmp";
    case "runpod":
    case "vastai":
      return "/workspace";
    case "featurize":
      return "/home/featurize/work";
    default:
      return "~/workspace";
  }
}

/**
 * Default currency per cloud GPU provider when no price label is present.
 */
export function defaultCurrencyForProvider(provider) {
  if (provider === "autodl" || provider === "featurize" || provider === "matpool") {
    return "CNY";
  }
  if (provider === "runpod" || provider === "vastai" || provider === "lambda") {
    return "USD";
  }
  return "CNY";
}

function sanitizeSlug(raw) {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
}

/**
 * Build a readable, collision-resistant suggested Octopus node_id slug.
 */
export function suggestNodeId(parsedSsh, provider = "custom") {
  const host = (parsedSsh?.host || "node").toLowerCase();
  const port = parsedSsh?.port || 22;
  const user = (parsedSsh?.user || "root").toLowerCase();

  if (provider === "autodl") {
    const region = host
      .replace(/^connect\./, "")
      .replace(/\.(?:seetacloud|autodl)\.[a-z.]+$/, "");
    return sanitizeSlug(`autodl-${region}-${port}`);
  }

  if (provider === "runpod") {
    if (host.endsWith(".runpod.io") && user && user !== "root") {
      return sanitizeSlug(`runpod-${user}`);
    }
    const octets = host.split(".");
    const shortHost = octets.length === 4 ? octets[3] : host.split(".")[0];
    return sanitizeSlug(port !== 22 ? `runpod-${shortHost}-${port}` : `runpod-${shortHost}`);
  }

  if (provider === "vastai") {
    const sub = host.replace(/\.vast\.ai$/, "");
    return sanitizeSlug(`vastai-${sub}-${port}`);
  }

  if (provider === "featurize" || provider === "matpool" || provider === "lambda") {
    const sub = host.split(".")[0];
    return sanitizeSlug(port !== 22 ? `${provider}-${sub}-${port}` : `${provider}-${sub}`);
  }

  const hostLabel = /^\d+\.\d+\.\d+\.\d+$/.test(host)
    ? host.replace(/\./g, "-")
    : host.split(".")[0];
  return sanitizeSlug(port !== 22 ? `ssh-${hostLabel}-${port}` : `ssh-${hostLabel}`);
}

/**
 * Extract, enrich, and deduplicate SSH compute instances from a block of text.
 */
export function extractInstances(text, { pageUrl = "" } = {}) {
  if (!text || typeof text !== "string") {
    return [];
  }

  const matches = findSshCommandsInText(text);
  if (matches.length === 0) {
    return [];
  }

  const byKey = new Map();

  for (let idx = 0; idx < matches.length; idx++) {
    const current = matches[idx];
    const prevEnd = idx > 0 ? matches[idx - 1].endIndex : 0;
    const nextStart = idx + 1 < matches.length ? matches[idx + 1].startIndex : text.length;

    const windowStart = Math.max(prevEnd, current.startIndex - 260);
    const windowEnd = Math.min(nextStart, current.endIndex + 220);
    const localContext = text.slice(windowStart, windowEnd);

    const { parsed } = current;
    const provider = detectProvider(parsed, { pageUrl, contextText: localContext });
    const price = extractPrice(localContext);
    const gpu = extractGpuInfo(localContext);
    const workdir = defaultWorkdirForProvider(provider);
    const nodeId = suggestNodeId(parsed, provider);

    const dedupeKey = `${parsed.user}@${parsed.host.toLowerCase()}:${parsed.port}|${parsed.proxyJump || ""}`;
    const existing = byKey.get(dedupeKey);

    if (!existing) {
      byKey.set(dedupeKey, {
        nodeId,
        sshCommand: parsed.sshCommand,
        provider,
        user: parsed.user,
        host: parsed.host,
        port: parsed.port,
        identityFile: parsed.identityFile,
        proxyJump: parsed.proxyJump,
        localForwards: parsed.localForwards,
        workdir,
        hourlyRate: price ? price.rate : 0,
        currency: price ? price.currency : defaultCurrencyForProvider(provider),
        gpuModel: gpu ? gpu.gpuModel : "",
        gpuCount: gpu ? gpu.gpuCount : 1,
      });
    } else {
      // Merge richer context discovered on duplicate occurrences (e.g. modal vs summary card)
      if (!existing.hourlyRate && price) {
        existing.hourlyRate = price.rate;
        existing.currency = price.currency;
      }
      if (!existing.gpuModel && gpu) {
        existing.gpuModel = gpu.gpuModel;
        existing.gpuCount = gpu.gpuCount;
      }
      if (!existing.identityFile && parsed.identityFile) {
        existing.identityFile = parsed.identityFile;
        existing.sshCommand = parsed.sshCommand;
      }
      if (existing.localForwards.length === 0 && parsed.localForwards.length > 0) {
        existing.localForwards = parsed.localForwards;
        existing.sshCommand = parsed.sshCommand;
      }
    }
  }

  return Array.from(byKey.values());
}

/**
 * Validate and normalize enrollment form inputs into the JSON body sent to
 * POST /api/v1/nodes/enroll.
 */
export function buildEnrollPayload(form = {}, { pageUrl = "" } = {}) {
  const rawSsh = String(form.ssh_command || "").trim();
  const parsed = parseSshCommand(rawSsh);
  if (!parsed) {
    throw new Error("请输入合法的 SSH 登录命令（例如: ssh -p 38122 root@connect.westb.seetacloud.com）");
  }

  const provider =
    form.provider && form.provider !== "auto"
      ? String(form.provider).trim()
      : detectProvider(parsed, { pageUrl });

  const nodeId = sanitizeSlug(String(form.node_id || "").trim()) || suggestNodeId(parsed, provider);
  const workdir = String(form.workdir || "").trim() || defaultWorkdirForProvider(provider);

  const parsedRate = Number.parseFloat(String(form.hourly_rate ?? "0"));
  const hourlyRate = Number.isFinite(parsedRate) && parsedRate >= 0 ? parsedRate : 0;

  const currency = String(form.currency || defaultCurrencyForProvider(provider))
    .trim()
    .toUpperCase();
  const billingMode = form.billing_mode === "per_gpu" ? "per_gpu" : "per_instance";

  let budgetLimit = null;
  if (form.budget_limit !== undefined && form.budget_limit !== null && String(form.budget_limit).trim() !== "") {
    const b = Number.parseFloat(String(form.budget_limit));
    if (Number.isFinite(b) && b > 0) {
      budgetLimit = b;
    }
  }

  const gpuModel = String(form.gpu_model || "").trim();
  const parsedGpuCount = Number.parseInt(String(form.gpu_count ?? "1"), 10);
  const gpuCount = Number.isInteger(parsedGpuCount) && parsedGpuCount > 0 ? parsedGpuCount : 1;

  const project = String(form.project || "default").trim() || "default";
  const password = form.password ? String(form.password) : "";

  const tags = [provider];
  if (gpuModel) {
    tags.push(gpuModel);
  }

  return {
    node_id: nodeId,
    ssh_command: parsed.sshCommand,
    host: parsed.host,
    user: parsed.user,
    port: parsed.port,
    identity_file: parsed.identityFile,
    proxy_jump: parsed.proxyJump,
    provider,
    password,
    workdir,
    hourly_rate: hourlyRate,
    currency,
    billing_mode: billingMode,
    budget_limit: budgetLimit,
    auto_shutdown_on_idle: Boolean(form.auto_shutdown_on_idle),
    start_billing: Boolean(form.start_billing),
    project,
    gpu_model: gpuModel,
    gpu_count: gpuCount,
    tags,
  };
}

function formatCurrencyBurn(currency, amount) {
  const sym = currency === "USD" ? "$" : currency === "CNY" ? "¥" : `${currency} `;
  return `${sym}${Number(amount).toFixed(2)}/h`;
}

/**
 * Normalize flexible GET /api/v1/status responses into a consistent UI view model.
 */
export function normalizeBridgeStatus(data = {}) {
  let rawNodes = [];
  if (Array.isArray(data?.nodes)) {
    rawNodes = data.nodes;
  } else if (data?.nodes && typeof data.nodes === "object") {
    rawNodes = Object.values(data.nodes);
  }

  const rawSessions = Array.isArray(data?.active_sessions)
    ? data.active_sessions
    : Array.isArray(data?.billing_sessions)
      ? data.billing_sessions
      : Array.isArray(data?.ledger?.active_sessions)
        ? data.ledger.active_sessions
        : [];

  const activeNodeIds = new Set();
  const activeSessionByNode = new Map();
  const burnByCurrency = new Map();

  for (const sess of rawSessions) {
    if (!sess || (sess.state && sess.state !== "active")) {
      continue;
    }
    if (sess.node_id) {
      activeNodeIds.add(sess.node_id);
      activeSessionByNode.set(sess.node_id, sess);
    }
    const rate = Number(sess.hourly_rate || 0);
    const mult = sess.billing_mode === "per_gpu" ? Math.max(1, Number(sess.gpu_count || 1)) : 1;
    const curr = String(sess.currency || "CNY").toUpperCase();
    if (rate > 0) {
      burnByCurrency.set(curr, (burnByCurrency.get(curr) || 0) + rate * mult);
    }
  }

  for (const n of rawNodes) {
    if (!n || !n.node_id) {
      continue;
    }
    if (n.billing_active || n.is_billing || n.active_session) {
      activeNodeIds.add(n.node_id);
      if (!activeSessionByNode.has(n.node_id)) {
        const cp = n.cost_policy || {};
        const rate = Number(cp.hourly_rate ?? n.hourly_rate ?? 0);
        const curr = String(cp.currency ?? n.currency ?? "CNY").toUpperCase();
        const mode = cp.billing_mode ?? n.billing_mode ?? "per_instance";
        const gpus = Math.max(1, Number(cp.gpu_count_override ?? n.gpu_count ?? 1));
        if (rate > 0) {
          burnByCurrency.set(curr, (burnByCurrency.get(curr) || 0) + (mode === "per_gpu" ? rate * gpus : rate));
        }
      }
    }
  }

  const explicitMap =
    data?.burn_rate_by_currency ||
    data?.hourly_burn_by_currency ||
    data?.cost_summary?.hourly_burn_by_currency;
  if (explicitMap && typeof explicitMap === "object") {
    burnByCurrency.clear();
    for (const [curr, val] of Object.entries(explicitMap)) {
      const num = Number(val);
      if (Number.isFinite(num) && num > 0) {
        burnByCurrency.set(curr.toUpperCase(), num);
      }
    }
  }

  let burnSummary = "¥0.00/h";
  if (burnByCurrency.size > 0) {
    burnSummary = Array.from(burnByCurrency.entries())
      .map(([curr, amt]) => formatCurrencyBurn(curr, amt))
      .join(" · ");
  } else if (typeof data?.fleet_burn_rate === "string" && data.fleet_burn_rate.trim()) {
    burnSummary = data.fleet_burn_rate.trim();
  } else if (typeof data?.burn_rate === "number" && data.burn_rate > 0) {
    burnSummary = formatCurrencyBurn(String(data?.currency || "CNY").toUpperCase(), data.burn_rate);
  }

  return {
    nodes: rawNodes,
    activeNodeIds,
    activeSessionByNode,
    burnSummary,
  };
}

