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
 * Built-in fallback ProviderProfile presets when Octopus Bridge is offline.
 */
export const BUILTIN_PROVIDER_PROFILES = Object.freeze([
  Object.freeze({
    provider_id: "autodl",
    display_name: "AutoDL",
    host_patterns: Object.freeze(["*.seetacloud.com", "*.autodl.com", "*.autodl.pro"]),
    default_workdir: "/root/autodl-tmp",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "direct",
    builtin: true,
  }),
  Object.freeze({
    provider_id: "runpod",
    display_name: "RunPod",
    host_patterns: Object.freeze(["*.runpod.io"]),
    default_workdir: "/workspace",
    default_currency: "USD",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "direct",
    builtin: true,
  }),
  Object.freeze({
    provider_id: "vastai",
    display_name: "Vast.ai",
    host_patterns: Object.freeze(["*.vast.ai"]),
    default_workdir: "/workspace",
    default_currency: "USD",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "direct",
    builtin: true,
  }),
  Object.freeze({
    provider_id: "featurize",
    display_name: "Featurize",
    host_patterns: Object.freeze(["*.featurize.cn"]),
    default_workdir: "/home/featurize/work",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "direct",
    builtin: true,
  }),
  Object.freeze({
    provider_id: "matpool",
    display_name: "Matpool",
    host_patterns: Object.freeze(["*.matpool.com"]),
    default_workdir: "~/workspace",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "direct",
    builtin: true,
  }),
  Object.freeze({
    provider_id: "lambda",
    display_name: "Lambda",
    host_patterns: Object.freeze(["*.lambdalabs.com", "*.lambda.ai"]),
    default_workdir: "~/workspace",
    default_currency: "USD",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "direct",
    builtin: true,
  }),
  Object.freeze({
    provider_id: "slurm",
    display_name: "Slurm Cluster",
    host_patterns: Object.freeze([]),
    default_workdir: "~/workspace",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "slurm_login",
    builtin: true,
  }),
  Object.freeze({
    provider_id: "custom",
    display_name: "Custom SSH",
    host_patterns: Object.freeze([]),
    default_workdir: "~/workspace",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "direct",
    builtin: true,
  }),
]);

const BUILTIN_PROFILE_BY_ID = new Map(
  BUILTIN_PROVIDER_PROFILES.map((p) => [p.provider_id, p])
);

/**
 * Normalize a raw ProviderProfile object into a consistent shape.
 */
export function normalizeProviderProfile(raw) {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const providerId = String(raw.provider_id ?? raw.id ?? "").trim();
  if (!providerId) {
    return null;
  }
  const builtinBase = BUILTIN_PROFILE_BY_ID.get(providerId);
  const displayName =
    String(raw.display_name ?? raw.name ?? builtinBase?.display_name ?? providerId).trim() ||
    providerId;
  const hostPatterns = Array.isArray(raw.host_patterns)
    ? raw.host_patterns.map((p) => String(p ?? "").trim()).filter(Boolean)
    : builtinBase
      ? [...builtinBase.host_patterns]
      : [];
  const defaultWorkdir =
    String(
      raw.default_workdir ??
        raw.workdir ??
        builtinBase?.default_workdir ??
        defaultWorkdirForProvider(providerId)
    ).trim() || "~/workspace";
  const defaultCurrency =
    String(
      raw.default_currency ??
        raw.currency ??
        builtinBase?.default_currency ??
        defaultCurrencyForProvider(providerId)
    )
      .trim()
      .toUpperCase() || "CNY";
  const defaultBillingMode =
    (raw.default_billing_mode ?? raw.billing_mode ?? builtinBase?.default_billing_mode) ===
    "per_gpu"
      ? "per_gpu"
      : "per_instance";
  const parsedRate = Number(
    raw.default_hourly_rate ?? raw.hourly_rate ?? builtinBase?.default_hourly_rate ?? 0
  );
  const defaultHourlyRate = Number.isFinite(parsedRate) && parsedRate >= 0 ? parsedRate : 0;
  const defaultAutoShutdown = Boolean(
    raw.default_auto_shutdown_on_idle ??
      raw.auto_shutdown_on_idle ??
      builtinBase?.default_auto_shutdown_on_idle ??
      false
  );
  const defaultRole =
    String(
      raw.default_role ??
        raw.role ??
        builtinBase?.default_role ??
        (providerId === "slurm" ? "slurm_login" : "direct")
    ).trim() || "direct";
  const isBuiltin =
    typeof raw.builtin === "boolean"
      ? raw.builtin
      : typeof raw.is_builtin === "boolean"
        ? raw.is_builtin
        : Boolean(builtinBase);

  return {
    ...raw,
    provider_id: providerId,
    display_name: displayName,
    host_patterns: hostPatterns,
    default_workdir: defaultWorkdir,
    default_currency: defaultCurrency,
    default_billing_mode: defaultBillingMode,
    default_hourly_rate: defaultHourlyRate,
    default_auto_shutdown_on_idle: defaultAutoShutdown,
    default_role: defaultRole,
    builtin: isBuiltin,
  };
}

/**
 * Merge remote synced ProviderProfiles with built-in presets so all 8 built-ins
 * plus any custom providers are always available in UI dropdowns and matchers.
 */
export function resolveProviderProfiles(providers = []) {
  const rawList = Array.isArray(providers)
    ? providers
    : providers && typeof providers === "object"
      ? Object.values(providers)
      : [];

  const byId = new Map();
  const orderedIds = [];

  for (const item of rawList) {
    const norm = normalizeProviderProfile(item);
    if (!norm) {
      continue;
    }
    if (!byId.has(norm.provider_id)) {
      orderedIds.push(norm.provider_id);
    }
    byId.set(norm.provider_id, norm);
  }

  for (const builtin of BUILTIN_PROVIDER_PROFILES) {
    if (!byId.has(builtin.provider_id)) {
      orderedIds.push(builtin.provider_id);
      byId.set(builtin.provider_id, normalizeProviderProfile(builtin));
    }
  }

  return orderedIds.map((id) => byId.get(id));
}

function globMatchHost(host, pattern) {
  const cleanHost = String(host || "")
    .trim()
    .toLowerCase();
  const cleanPattern = String(pattern || "")
    .trim()
    .toLowerCase();
  if (!cleanHost || !cleanPattern) {
    return false;
  }
  if (cleanPattern.startsWith(".") && !cleanPattern.includes("*") && !cleanPattern.includes("?")) {
    return cleanHost.endsWith(cleanPattern) || cleanHost === cleanPattern.slice(1);
  }
  const escaped = cleanPattern
    .replace(/[.+^${}()|[\]\\]/g, "\\$&")
    .replace(/\*/g, ".*")
    .replace(/\?/g, ".");
  return new RegExp(`^${escaped}$`, "i").test(cleanHost);
}

function matchesAnyHostPattern(hosts, patterns) {
  if (!Array.isArray(patterns) || patterns.length === 0) {
    return false;
  }
  for (const h of hosts) {
    if (!h) {
      continue;
    }
    for (const pat of patterns) {
      if (globMatchHost(h, pat)) {
        return true;
      }
    }
  }
  return false;
}

function extractJumpHosts(proxyJump) {
  if (!proxyJump || typeof proxyJump !== "string") {
    return [];
  }
  return proxyJump
    .split(",")
    .map((hop) => {
      const trimmed = hop.trim();
      const withoutUser = trimmed.includes("@") ? trimmed.split("@").pop() : trimmed;
      return (withoutUser || "").split(":")[0].trim().toLowerCase();
    })
    .filter(Boolean);
}

function extractHostnameFromUrl(pageUrl) {
  if (!pageUrl || typeof pageUrl !== "string") {
    return "";
  }
  try {
    return new URL(pageUrl).hostname.toLowerCase();
  } catch {
    return "";
  }
}

/**
 * Match a parsed SSH target against custom ProviderProfiles (via wildcard/glob
 * host_patterns) BEFORE falling back to built-in provider detection.
 */
export function matchProviderFromProfiles(
  parsedSsh,
  { pageUrl = "", contextText = "", providers = [] } = {}
) {
  const parsed =
    typeof parsedSsh === "string" ? parseSshCommand(parsedSsh) : parsedSsh || {};
  const catalog = resolveProviderProfiles(providers);
  const byId = new Map(catalog.map((p) => [p.provider_id, p]));

  const customProfiles = catalog.filter((p) => !p.builtin);
  const builtinProfiles = catalog.filter((p) => p.builtin);

  const sshHost = String(parsed?.host || "")
    .trim()
    .toLowerCase();
  const sshAndJumpHosts = [sshHost, ...extractJumpHosts(parsed?.proxyJump)].filter(Boolean);

  // 1. Custom ProviderProfiles host_patterns match FIRST (including private subnets like 10.88.*)
  if (sshAndJumpHosts.length > 0) {
    for (const profile of customProfiles) {
      if (matchesAnyHostPattern(sshAndJumpHosts, profile.host_patterns)) {
        return profile;
      }
    }
  }

  // 2. Built-in ProviderProfiles host_patterns match next on deterministic SSH host
  if (sshHost) {
    for (const profile of builtinProfiles) {
      if (matchesAnyHostPattern([sshHost], profile.host_patterns)) {
        return profile;
      }
    }
  }

  // 3. Page URL host / context match for custom providers exposing raw public IPs
  if (!PRIVATE_IPV4_RE.test(sshHost) && !parsed?.proxyJump) {
    const pageHost = extractHostnameFromUrl(pageUrl);
    const lowerUrl = String(pageUrl || "").toLowerCase();
    const lowerCtx = String(contextText || "").toLowerCase();
    for (const profile of customProfiles) {
      if (pageHost && matchesAnyHostPattern([pageHost], profile.host_patterns)) {
        return profile;
      }
      const pid = profile.provider_id.toLowerCase();
      if (pid.length >= 3 && (lowerUrl.includes(pid) || lowerCtx.includes(pid))) {
        return profile;
      }
    }
  }

  // 4. Built-in heuristic fallback
  const fallbackId = detectProvider(parsed, { pageUrl, contextText });
  return byId.get(fallbackId) || byId.get("custom") || normalizeProviderProfile(BUILTIN_PROVIDER_PROFILES[7]);
}

/**
 * Apply a ProviderProfile's template defaults onto a candidate instance,
 * preserving any explicit hourlyRate scraped from the webpage.
 */
export function applyProviderProfile(candidate = {}, profile = null) {
  const normProfile =
    typeof profile === "string"
      ? normalizeProviderProfile(BUILTIN_PROFILE_BY_ID.get(profile) || { provider_id: profile })
      : normalizeProviderProfile(profile) ||
        normalizeProviderProfile(BUILTIN_PROFILE_BY_ID.get("custom"));

  const existingRate = Number(candidate?.hourlyRate ?? 0);
  const hasExplicitWebpagePrice = Number.isFinite(existingRate) && existingRate > 0;
  const hourlyRate = hasExplicitWebpagePrice ? existingRate : normProfile.default_hourly_rate;
  const currency =
    hasExplicitWebpagePrice && candidate?.scrapedCurrency
      ? String(candidate.scrapedCurrency).toUpperCase()
      : normProfile.default_currency;

  const next = {
    ...candidate,
    provider: normProfile.provider_id,
    workdir: normProfile.default_workdir,
    currency,
    billing_mode: normProfile.default_billing_mode,
    auto_shutdown_on_idle: Boolean(normProfile.default_auto_shutdown_on_idle),
    role: normProfile.default_role,
    hourlyRate,
  };

  if (!next.nodeId && next.host) {
    next.nodeId = suggestNodeId(next, normProfile.provider_id);
  }

  return next;
}

/**
 * Group registered nodes by provider_id with resolved ProviderProfile display names.
 */
export function groupNodesByProvider(nodes = [], providers = []) {
  const catalog = resolveProviderProfiles(providers);
  const byId = new Map(catalog.map((p) => [p.provider_id, p]));
  const groupsMap = new Map();

  const list = Array.isArray(nodes) ? nodes : [];
  for (const node of list) {
    if (!node || typeof node !== "object") {
      continue;
    }
    const providerId = String(node.provider || "custom").trim() || "custom";
    let group = groupsMap.get(providerId);
    if (!group) {
      const profile = byId.get(providerId);
      group = {
        provider_id: providerId,
        display_name: profile ? profile.display_name : providerId,
        nodes: [],
      };
      groupsMap.set(providerId, group);
    }
    group.nodes.push(node);
  }

  return Array.from(groupsMap.values());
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
  if (provider && provider !== "custom") {
    return sanitizeSlug(
      port !== 22 ? `${provider}-${hostLabel}-${port}` : `${provider}-${hostLabel}`
    );
  }
  return sanitizeSlug(port !== 22 ? `ssh-${hostLabel}-${port}` : `ssh-${hostLabel}`);
}

/**
 * Extract, enrich, and deduplicate SSH compute instances from a block of text.
 */
export function extractInstances(text, { pageUrl = "", providers = [] } = {}) {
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
    const nlAfterPrev = idx > 0 ? text.indexOf("\n", prevEnd) : -1;
    const prevBoundary =
      idx > 0 && nlAfterPrev !== -1 && nlAfterPrev < current.startIndex
        ? nlAfterPrev + 1
        : prevEnd;

    const nextStart = idx + 1 < matches.length ? matches[idx + 1].startIndex : text.length;
    const nlBeforeNext =
      idx + 1 < matches.length ? text.lastIndexOf("\n", nextStart - 1) : -1;
    const nextBoundary =
      idx + 1 < matches.length && nlBeforeNext >= current.endIndex
        ? nlBeforeNext
        : nextStart;

    const windowStart = Math.max(prevBoundary, current.startIndex - 260);
    const windowEnd = Math.min(nextBoundary, current.endIndex + 220);
    const localContext = text.slice(windowStart, windowEnd);

    const { parsed } = current;
    const matchedProfile = matchProviderFromProfiles(parsed, {
      pageUrl,
      contextText: localContext,
      providers,
    });
    const provider = matchedProfile.provider_id;
    const price = extractPrice(localContext);
    const gpu = extractGpuInfo(localContext);
    const nodeId = suggestNodeId(parsed, provider);

    const dedupeKey = `${parsed.user}@${parsed.host.toLowerCase()}:${parsed.port}|${parsed.proxyJump || ""}`;
    const existing = byKey.get(dedupeKey);

    if (!existing) {
      const baseCandidate = {
        nodeId,
        sshCommand: parsed.sshCommand,
        user: parsed.user,
        host: parsed.host,
        port: parsed.port,
        identityFile: parsed.identityFile,
        proxyJump: parsed.proxyJump,
        localForwards: parsed.localForwards,
        hourlyRate: price ? price.rate : 0,
        scrapedHourlyRate: price ? price.rate : null,
        scrapedCurrency: price ? price.currency : null,
        gpuModel: gpu ? gpu.gpuModel : "",
        gpuCount: gpu ? gpu.gpuCount : 1,
      };
      byKey.set(dedupeKey, applyProviderProfile(baseCandidate, matchedProfile));
    } else {
      // Merge richer context discovered on duplicate occurrences (e.g. modal vs summary card)
      if (!existing.scrapedHourlyRate && price) {
        existing.hourlyRate = price.rate;
        existing.scrapedHourlyRate = price.rate;
        existing.scrapedCurrency = price.currency;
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
export function buildEnrollPayload(form = {}, { pageUrl = "", providers = [] } = {}) {
  const rawSsh = String(form.ssh_command || "").trim();
  const parsed = parseSshCommand(rawSsh);
  if (!parsed) {
    throw new Error("请输入合法的 SSH 登录命令（例如: ssh -p 38122 root@connect.westb.seetacloud.com）");
  }

  const catalog = resolveProviderProfiles(providers);
  const byId = new Map(catalog.map((p) => [p.provider_id, p]));

  const provider =
    form.provider && form.provider !== "auto"
      ? String(form.provider).trim()
      : matchProviderFromProfiles(parsed, { pageUrl, providers: catalog }).provider_id;

  const profile = byId.get(provider);
  const nodeId = sanitizeSlug(String(form.node_id || "").trim()) || suggestNodeId(parsed, provider);
  const workdir =
    String(form.workdir || "").trim() ||
    profile?.default_workdir ||
    defaultWorkdirForProvider(provider);

  const parsedRate = Number.parseFloat(String(form.hourly_rate ?? ""));
  const hourlyRate =
    Number.isFinite(parsedRate) && parsedRate >= 0
      ? parsedRate
      : profile?.default_hourly_rate ?? 0;

  const currency = String(
    form.currency || profile?.default_currency || defaultCurrencyForProvider(provider)
  )
    .trim()
    .toUpperCase();
  const billingMode =
    (form.billing_mode || profile?.default_billing_mode) === "per_gpu"
      ? "per_gpu"
      : "per_instance";
  const rawRole = String(
    form.role || profile?.default_role || (provider === "slurm" ? "slurm_login" : "direct")
  ).trim();
  const role = rawRole === "worker" ? "direct" : rawRole;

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

  const rawVisibility = String(form.visibility ?? "")
    .trim()
    .toLowerCase();
  const visibility = rawVisibility === "private" ? "private" : "public";
  const workspaceId =
    form.workspace_id !== undefined && form.workspace_id !== null
      ? String(form.workspace_id).trim()
      : "";

  const tags = [provider];
  if (gpuModel) {
    tags.push(gpuModel);
  }

  const payload = {
    node_id: nodeId,
    ssh_command: parsed.sshCommand,
    host: parsed.host,
    user: parsed.user,
    port: parsed.port,
    identity_file: parsed.identityFile,
    proxy_jump: parsed.proxyJump,
    provider,
    role,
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
    visibility,
    tags,
  };

  if (workspaceId) {
    payload.workspace_id = workspaceId;
  }

  return payload;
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

  let rawProviders = [];
  if (Array.isArray(data?.providers)) {
    rawProviders = data.providers;
  } else if (data?.providers && typeof data.providers === "object") {
    rawProviders = Object.values(data.providers);
  }
  const providers = rawProviders.map(normalizeProviderProfile).filter(Boolean);

  return {
    nodes: rawNodes,
    providers,
    activeNodeIds,
    activeSessionByNode,
    burnSummary,
  };
}

