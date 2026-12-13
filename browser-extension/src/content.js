(() => {
  // browser-extension/src/detector.mjs
  var VALUE_SSH_FLAGS = /* @__PURE__ */ new Set([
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
    "-w"
  ]);
  var BOOLEAN_SSH_FLAG_RE = /^-[46AaCfGgKkMNnqsTtVvXxY]+$/;
  var ATTACHED_FLAG_RE = /^-(p|i|J|L|R|D|o|l|F)(.+)$/;
  var HOSTNAME_RE = /^(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*|\[[0-9a-fA-F:]+\])$/;
  var USER_RE = /^[A-Za-z0-9._-]+$/;
  var PRIVATE_IPV4_RE = /^(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|127\.\d{1,3}\.\d{1,3}\.\d{1,3})$/;
  var GPU_CORE_PATTERN = "(?:RTX\\s*(?:PRO\\s*)?\\d{4}(?:\\s*(?:Ti|SUPER|Ada)|D)?|RTX\\s*A\\d{4}|(?:A800|H800|A100|H100|H200|B200|B100|H20|L40S?|L20|L4|T4|V100S?|P100|A40|A30|A16|A10G?)(?:-(?:SXM\\d?|PCIE|NVL))?(?:-\\d+G(?:B)?)?)(?:\\s+\\d+\\s*GB)?";
  var GPU_MODEL_FIRST_RE = new RegExp(
    `(?:NVIDIA\\s+)?(?:GeForce\\s+|Tesla\\s+)?(${GPU_CORE_PATTERN})\\s*[*xX×]\\s*(\\d+)`,
    "i"
  );
  var GPU_COUNT_FIRST_RE = new RegExp(
    `(\\d+)\\s*[*xX×]\\s*(?:NVIDIA\\s+)?(?:GeForce\\s+|Tesla\\s+)?(${GPU_CORE_PATTERN})`,
    "i"
  );
  var GPU_SOLO_RE = new RegExp(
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
    if (token !== "localhost" && !token.includes(".") && !token.startsWith("[")) {
      return null;
    }
    return { user: null, host: token, token };
  }
  function parseSshCommand(rawText) {
    if (!rawText || typeof rawText !== "string") {
      return null;
    }
    const matches = findSshCommandsInText(rawText);
    return matches.length > 0 ? matches[0].parsed : null;
  }
  function findSshCommandsInText(text) {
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
              localForwards
            }
          });
        }
      }
      offset += line.length + 1;
    }
    return results;
  }
  function extractPrice(text) {
    if (!text || typeof text !== "string") {
      return null;
    }
    const patterns = [
      {
        re: /[¥￥]\s*(\d+(?:\.\d+)?)\s*\/\s*(?:小时|时|hr|hour|h)\b/i,
        // Note: \b after Chinese characters doesn't match in JS regex! Avoid \b after CJK!
        currency: "CNY"
      }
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
  function extractGpuInfo(text) {
    if (!text || typeof text !== "string") {
      return null;
    }
    let m = text.match(GPU_MODEL_FIRST_RE);
    if (m) {
      return {
        gpuModel: normalizeGpuModel(m[1]),
        gpuCount: Number.parseInt(m[2], 10)
      };
    }
    m = text.match(GPU_COUNT_FIRST_RE);
    if (m) {
      return {
        gpuModel: normalizeGpuModel(m[2]),
        gpuCount: Number.parseInt(m[1], 10)
      };
    }
    m = text.match(GPU_SOLO_RE);
    if (m) {
      return {
        gpuModel: normalizeGpuModel(m[1]),
        gpuCount: 1
      };
    }
    return null;
  }
  function normalizeGpuModel(raw) {
    return raw.trim().replace(/\s+/g, " ");
  }
  function detectProvider(parsedSsh, { pageUrl = "", contextText = "" } = {}) {
    const host = (parsedSsh?.host || "").toLowerCase();
    const url = (pageUrl || "").toLowerCase();
    const ctx = (contextText || "").toLowerCase();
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
    if (PRIVATE_IPV4_RE.test(host) || parsedSsh?.proxyJump) {
      return "custom";
    }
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
  function defaultWorkdirForProvider(provider) {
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
  function defaultCurrencyForProvider(provider) {
    if (provider === "autodl" || provider === "featurize" || provider === "matpool") {
      return "CNY";
    }
    if (provider === "runpod" || provider === "vastai" || provider === "lambda") {
      return "USD";
    }
    return "CNY";
  }
  function sanitizeSlug(raw) {
    return raw.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/-+/g, "-").replace(/^-|-$/g, "");
  }
  function suggestNodeId(parsedSsh, provider = "custom") {
    const host = (parsedSsh?.host || "node").toLowerCase();
    const port = parsedSsh?.port || 22;
    const user = (parsedSsh?.user || "root").toLowerCase();
    if (provider === "autodl") {
      const region = host.replace(/^connect\./, "").replace(/\.(?:seetacloud|autodl)\.[a-z.]+$/, "");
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
    const hostLabel = /^\d+\.\d+\.\d+\.\d+$/.test(host) ? host.replace(/\./g, "-") : host.split(".")[0];
    return sanitizeSlug(port !== 22 ? `ssh-${hostLabel}-${port}` : `ssh-${hostLabel}`);
  }
  function buildEnrollPayload(form = {}, { pageUrl = "" } = {}) {
    const rawSsh = String(form.ssh_command || "").trim();
    const parsed = parseSshCommand(rawSsh);
    if (!parsed) {
      throw new Error("请输入合法的 SSH 登录命令（例如: ssh -p 38122 root@connect.westb.seetacloud.com）");
    }
    const provider = form.provider && form.provider !== "auto" ? String(form.provider).trim() : detectProvider(parsed, { pageUrl });
    const nodeId = sanitizeSlug(String(form.node_id || "").trim()) || suggestNodeId(parsed, provider);
    const workdir = String(form.workdir || "").trim() || defaultWorkdirForProvider(provider);
    const parsedRate = Number.parseFloat(String(form.hourly_rate ?? "0"));
    const hourlyRate = Number.isFinite(parsedRate) && parsedRate >= 0 ? parsedRate : 0;
    const currency = String(form.currency || defaultCurrencyForProvider(provider)).trim().toUpperCase();
    const billingMode = form.billing_mode === "per_gpu" ? "per_gpu" : "per_instance";
    let budgetLimit = null;
    if (form.budget_limit !== void 0 && form.budget_limit !== null && String(form.budget_limit).trim() !== "") {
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
      tags
    };
  }
  function formatCurrencyBurn(currency, amount) {
    const sym = currency === "USD" ? "$" : currency === "CNY" ? "¥" : `${currency} `;
    return `${sym}${Number(amount).toFixed(2)}/h`;
  }
  function normalizeBridgeStatus(data = {}) {
    let rawNodes = [];
    if (Array.isArray(data?.nodes)) {
      rawNodes = data.nodes;
    } else if (data?.nodes && typeof data.nodes === "object") {
      rawNodes = Object.values(data.nodes);
    }
    const rawSessions = Array.isArray(data?.active_sessions) ? data.active_sessions : Array.isArray(data?.billing_sessions) ? data.billing_sessions : Array.isArray(data?.ledger?.active_sessions) ? data.ledger.active_sessions : [];
    const activeNodeIds = /* @__PURE__ */ new Set();
    const activeSessionByNode = /* @__PURE__ */ new Map();
    const burnByCurrency = /* @__PURE__ */ new Map();
    for (const sess of rawSessions) {
      if (!sess || sess.state && sess.state !== "active") {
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
    const explicitMap = data?.burn_rate_by_currency || data?.hourly_burn_by_currency || data?.cost_summary?.hourly_burn_by_currency;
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
      burnSummary = Array.from(burnByCurrency.entries()).map(([curr, amt]) => formatCurrencyBurn(curr, amt)).join(" · ");
    } else if (typeof data?.fleet_burn_rate === "string" && data.fleet_burn_rate.trim()) {
      burnSummary = data.fleet_burn_rate.trim();
    } else if (typeof data?.burn_rate === "number" && data.burn_rate > 0) {
      burnSummary = formatCurrencyBurn(String(data?.currency || "CNY").toUpperCase(), data.burn_rate);
    }
    return {
      nodes: rawNodes,
      activeNodeIds,
      activeSessionByNode,
      burnSummary
    };
  }

  // browser-extension/src/content_entry.mjs
  (() => {
    if (window.__OCTOPUS_COMPANION_ACTIVE__) {
      if (typeof window.__OCTOPUS_RESCAN__ === "function") {
        window.__OCTOPUS_RESCAN__();
      }
      return;
    }
    window.__OCTOPUS_COMPANION_ACTIVE__ = true;
    const HOST_ID = "octopus-companion-shadow-host";
    const PILL_ATTR = "data-octopus-pill-for";
    const GUARD_ATTR = "data-octopus-bound-key";
    const IGNORED_TAGS = /* @__PURE__ */ new Set([
      "SCRIPT",
      "STYLE",
      "NOSCRIPT",
      "TEXTAREA",
      "SVG",
      "OPTION",
      "HEAD"
    ]);
    const instancesByKey = /* @__PURE__ */ new Map();
    let selectedKey = "";
    let drawerOpen = false;
    let configExpanded = false;
    let bridgeState = {
      port: 27182,
      hasToken: false,
      connected: false,
      burnSummary: "¥0.00/h",
      activeNodeIds: /* @__PURE__ */ new Set()
    };
    function sendBgMessage(payload) {
      return new Promise((resolve) => {
        try {
          chrome.runtime.sendMessage(payload, (response) => {
            if (chrome.runtime.lastError) {
              resolve({
                ok: false,
                error: chrome.runtime.lastError.message || "扩展后台通信失败"
              });
              return;
            }
            resolve(response || { ok: false, error: "扩展后台无响应" });
          });
        } catch (err) {
          resolve({
            ok: false,
            error: err instanceof Error ? err.message : String(err)
          });
        }
      });
    }
    function makeDedupeKey(parsed) {
      return `${parsed.user}@${parsed.host.toLowerCase()}:${parsed.port}|${parsed.proxyJump || ""}`;
    }
    function findContextContainer(el) {
      if (!el || !el.closest) {
        return el;
      }
      const semantic = el.closest(
        "tr, [class*='instance'], [class*='pod'], [class*='card'], [class*='machine'], [class*='server'], [class*='item'], [class*='row'], li, article"
      );
      if (semantic && (semantic.innerText || "").length <= 2400) {
        return semantic;
      }
      let cur = el;
      for (let depth = 0; depth < 4 && cur.parentElement; depth++) {
        const next = cur.parentElement;
        const len = (next.innerText || "").length;
        if (len > 2200) {
          break;
        }
        cur = next;
      }
      return cur;
    }
    function upsertInstanceFromParsed(parsed, contextText) {
      const key = makeDedupeKey(parsed);
      const provider = detectProvider(parsed, {
        pageUrl: window.location.href,
        contextText
      });
      const price = extractPrice(contextText);
      const gpu = extractGpuInfo(contextText);
      const existing = instancesByKey.get(key);
      if (!existing) {
        const entry = {
          key,
          nodeId: suggestNodeId(parsed, provider),
          sshCommand: parsed.sshCommand,
          provider,
          user: parsed.user,
          host: parsed.host,
          port: parsed.port,
          identityFile: parsed.identityFile,
          proxyJump: parsed.proxyJump,
          workdir: defaultWorkdirForProvider(provider),
          hourlyRate: price ? price.rate : 0,
          currency: price ? price.currency : defaultCurrencyForProvider(provider),
          gpuModel: gpu ? gpu.gpuModel : "",
          gpuCount: gpu ? gpu.gpuCount : 1
        };
        instancesByKey.set(key, entry);
        return entry;
      }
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
      return existing;
    }
    function injectInlinePill(anchorEl, instanceKey) {
      if (!anchorEl || !anchorEl.parentNode) {
        return;
      }
      if (anchorEl.closest(`#${HOST_ID}`) || anchorEl.closest("[data-octopus-ui]")) {
        return;
      }
      const existingGuard = anchorEl.getAttribute(GUARD_ATTR);
      if (existingGuard === instanceKey) {
        const next = anchorEl.nextElementSibling;
        if (next && next.getAttribute(PILL_ATTR) === instanceKey) {
          return;
        }
      }
      if (anchorEl.nextElementSibling && anchorEl.nextElementSibling.hasAttribute(PILL_ATTR)) {
        anchorEl.nextElementSibling.remove();
      }
      anchorEl.setAttribute(GUARD_ATTR, instanceKey);
      const pill = document.createElement("button");
      pill.type = "button";
      pill.setAttribute("data-octopus-ui", "inline-pill");
      pill.setAttribute(PILL_ATTR, instanceKey);
      pill.textContent = "🐙 导入 Octopus";
      pill.title = "一键导入该算力节点至 Antigravity Octopus 并开启计费保护";
      pill.style.cssText = [
        "display:inline-flex",
        "align-items:center",
        "gap:4px",
        "margin-left:6px",
        "padding:2px 8px",
        "border-radius:999px",
        "border:1px solid rgba(56,189,248,0.55)",
        "background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%)",
        "color:#38bdf8",
        "font-size:12px",
        "font-weight:600",
        "line-height:1.4",
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif",
        "cursor:pointer",
        "vertical-align:middle",
        "box-shadow:0 1px 4px rgba(15,23,42,0.28)",
        "transition:transform 0.12s ease,border-color 0.12s ease",
        "z-index:2"
      ].join(";");
      pill.addEventListener("mouseenter", () => {
        pill.style.borderColor = "#7dd3fc";
        pill.style.transform = "translateY(-1px)";
      });
      pill.addEventListener("mouseleave", () => {
        pill.style.borderColor = "rgba(56,189,248,0.55)";
        pill.style.transform = "translateY(0)";
      });
      pill.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        openDrawerForKey(instanceKey);
      });
      anchorEl.insertAdjacentElement("afterend", pill);
    }
    function scanDom() {
      if (!document.body) {
        return;
      }
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
          const val = node.nodeValue;
          if (!val || !val.includes("ssh")) {
            return NodeFilter.FILTER_SKIP;
          }
          const parent = node.parentElement;
          if (!parent || IGNORED_TAGS.has(parent.tagName)) {
            return NodeFilter.FILTER_REJECT;
          }
          if (parent.closest(`#${HOST_ID}`) || parent.closest("[data-octopus-ui]")) {
            return NodeFilter.FILTER_REJECT;
          }
          return NodeFilter.FILTER_ACCEPT;
        }
      });
      const anchorCandidates = [];
      let currentNode;
      while (currentNode = walker.nextNode()) {
        const matches = findSshCommandsInText(currentNode.nodeValue || "");
        if (matches.length > 0 && currentNode.parentElement) {
          anchorCandidates.push({
            el: currentNode.parentElement,
            parsed: matches[0].parsed
          });
        }
      }
      const inputs = document.querySelectorAll(
        "input[readonly], input[type='text'], textarea[readonly]"
      );
      for (const input of inputs) {
        if (input.closest(`#${HOST_ID}`)) {
          continue;
        }
        const val = input.value || input.getAttribute("value") || "";
        if (!val.includes("ssh")) {
          continue;
        }
        const parsed = parseSshCommand(val);
        if (parsed) {
          anchorCandidates.push({ el: input, parsed });
        }
      }
      let changed = false;
      const prevCount = instancesByKey.size;
      for (const { el, parsed } of anchorCandidates) {
        const container = findContextContainer(el);
        const contextText = (container?.innerText || container?.textContent || "").slice(0, 2400);
        const entry = upsertInstanceFromParsed(parsed, contextText);
        injectInlinePill(el, entry.key);
        changed = true;
      }
      if (changed || instancesByKey.size !== prevCount) {
        if (!selectedKey && instancesByKey.size > 0) {
          selectedKey = instancesByKey.keys().next().value;
        }
        updateFloatingBadge();
        if (drawerOpen) {
          renderInstanceChips();
        }
      }
    }
    let shadowRoot = null;
    let badgeEl = null;
    let drawerBackdropEl = null;
    let drawerEl = null;
    function ensureShadowUi() {
      if (shadowRoot && document.getElementById(HOST_ID)) {
        return;
      }
      const host = document.createElement("div");
      host.id = HOST_ID;
      host.setAttribute("data-octopus-ui", "shadow-host");
      host.style.cssText = "all:initial;position:fixed;z-index:2147483646;pointer-events:none;inset:0;";
      (document.body || document.documentElement).appendChild(host);
      shadowRoot = host.attachShadow({ mode: "open" });
      for (const evtName of ["keydown", "keyup", "keypress"]) {
        shadowRoot.addEventListener(evtName, (e) => {
          e.stopPropagation();
        });
      }
      shadowRoot.innerHTML = `
      <style>
        :host {
          all: initial;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
          color: #e2e8f0;
        }
        * {
          box-sizing: border-box;
        }
        .oct-badge {
          position: fixed;
          right: 20px;
          bottom: 20px;
          pointer-events: auto;
          display: none;
          align-items: center;
          gap: 8px;
          padding: 10px 15px;
          border-radius: 999px;
          border: 1px solid rgba(56, 189, 248, 0.5);
          background: rgba(15, 23, 42, 0.94);
          backdrop-filter: blur(10px);
          color: #f8fafc;
          font-size: 13px;
          font-weight: 600;
          cursor: pointer;
          box-shadow: 0 10px 28px rgba(2, 6, 23, 0.55), 0 0 0 1px rgba(56, 189, 248, 0.15);
          transition: transform 0.16s ease, border-color 0.16s ease, box-shadow 0.16s ease;
        }
        .oct-badge:hover {
          transform: translateY(-2px);
          border-color: #38bdf8;
          box-shadow: 0 14px 32px rgba(2, 6, 23, 0.7), 0 0 12px rgba(56, 189, 248, 0.3);
        }
        .oct-badge-dot {
          width: 8px;
          height: 8px;
          border-radius: 50%;
          background: #22c55e;
          box-shadow: 0 0 8px #22c55e;
        }
        .oct-backdrop {
          position: fixed;
          inset: 0;
          background: rgba(2, 6, 23, 0.48);
          backdrop-filter: blur(2px);
          pointer-events: auto;
          display: none;
        }
        .oct-drawer {
          position: fixed;
          top: 0;
          right: 0;
          bottom: 0;
          width: 420px;
          max-width: 94vw;
          background: #0f172a;
          border-left: 1px solid #1e293b;
          box-shadow: -16px 0 48px rgba(2, 6, 23, 0.72);
          pointer-events: auto;
          display: none;
          flex-direction: column;
          color: #e2e8f0;
          overflow: hidden;
        }
        .oct-header {
          padding: 16px 18px;
          background: linear-gradient(180deg, #1e293b 0%, #0f172a 100%);
          border-bottom: 1px solid #1e293b;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
        }
        .oct-title-wrap {
          display: flex;
          flex-direction: column;
          gap: 3px;
        }
        .oct-title {
          font-size: 15px;
          font-weight: 700;
          color: #f8fafc;
          display: flex;
          align-items: center;
          gap: 6px;
        }
        .oct-subtitle {
          font-size: 11.5px;
          color: #94a3b8;
          display: flex;
          align-items: center;
          gap: 8px;
        }
        .oct-conn-pill {
          display: inline-flex;
          align-items: center;
          gap: 4px;
          padding: 2px 7px;
          border-radius: 999px;
          font-size: 11px;
          font-weight: 600;
          background: #1e293b;
          color: #cbd5e1;
          border: 1px solid #334155;
        }
        .oct-conn-pill.ok {
          background: rgba(34, 197, 94, 0.14);
          color: #4ade80;
          border-color: rgba(34, 197, 94, 0.35);
        }
        .oct-conn-pill.warn {
          background: rgba(245, 158, 11, 0.14);
          color: #fbbf24;
          border-color: rgba(245, 158, 11, 0.35);
        }
        .oct-header-actions {
          display: flex;
          align-items: center;
          gap: 6px;
        }
        .oct-icon-btn {
          background: #1e293b;
          border: 1px solid #334155;
          color: #cbd5e1;
          border-radius: 7px;
          padding: 5px 9px;
          font-size: 12px;
          cursor: pointer;
        }
        .oct-icon-btn:hover {
          border-color: #38bdf8;
          color: #f8fafc;
        }
        .oct-body {
          flex: 1;
          overflow-y: auto;
          padding: 14px 18px 20px;
          display: flex;
          flex-direction: column;
          gap: 13px;
        }
        .oct-config-box {
          background: #131c31;
          border: 1px solid rgba(56, 189, 248, 0.35);
          border-radius: 10px;
          padding: 12px;
          display: none;
          flex-direction: column;
          gap: 9px;
        }
        .oct-config-box.open {
          display: flex;
        }
        .oct-section-label {
          font-size: 11.5px;
          font-weight: 700;
          color: #94a3b8;
          text-transform: uppercase;
          letter-spacing: 0.03em;
        }
        .oct-chips {
          display: flex;
          flex-direction: column;
          gap: 6px;
        }
        .oct-chip {
          text-align: left;
          padding: 9px 11px;
          border-radius: 9px;
          border: 1px solid #1e293b;
          background: #162033;
          color: #e2e8f0;
          cursor: pointer;
          display: flex;
          flex-direction: column;
          gap: 3px;
          transition: border-color 0.14s ease, background 0.14s ease;
        }
        .oct-chip:hover {
          border-color: #334155;
        }
        .oct-chip.active {
          border-color: #38bdf8;
          background: rgba(56, 189, 248, 0.1);
        }
        .oct-chip-top {
          display: flex;
          align-items: center;
          justify-content: space-between;
          font-size: 12.5px;
          font-weight: 600;
          color: #f8fafc;
        }
        .oct-chip-meta {
          font-size: 11px;
          color: #94a3b8;
          font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
        }
        .oct-tag {
          display: inline-block;
          padding: 1px 6px;
          border-radius: 5px;
          font-size: 10.5px;
          font-weight: 600;
          background: rgba(56, 189, 248, 0.15);
          color: #7dd3fc;
        }
        .oct-grid-2 {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 10px;
        }
        .oct-field {
          display: flex;
          flex-direction: column;
          gap: 4px;
        }
        .oct-field label {
          font-size: 11.5px;
          font-weight: 600;
          color: #cbd5e1;
        }
        .oct-hint {
          font-size: 10.5px;
          color: #64748b;
          line-height: 1.35;
        }
        input[type="text"],
        input[type="password"],
        input[type="number"],
        select {
          width: 100%;
          padding: 7px 10px;
          border-radius: 7px;
          border: 1px solid #334155;
          background: #0b1120;
          color: #f8fafc;
          font-size: 12.5px;
          outline: none;
        }
        input:focus,
        select:focus {
          border-color: #38bdf8;
          box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.18);
        }
        .oct-mono {
          font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
          font-size: 12px;
        }
        .oct-checks {
          display: flex;
          flex-direction: column;
          gap: 7px;
          padding: 10px 12px;
          border-radius: 9px;
          background: #131c31;
          border: 1px solid #1e293b;
        }
        .oct-check-row {
          display: flex;
          align-items: center;
          gap: 8px;
          font-size: 12.5px;
          color: #e2e8f0;
          cursor: pointer;
        }
        .oct-check-row input[type="checkbox"] {
          width: 15px;
          height: 15px;
          accent-color: #38bdf8;
          cursor: pointer;
        }
        .oct-status {
          display: none;
          padding: 10px 12px;
          border-radius: 9px;
          font-size: 12.5px;
          line-height: 1.45;
          word-break: break-word;
        }
        .oct-status.show {
          display: block;
        }
        .oct-status.ok {
          background: rgba(34, 197, 94, 0.14);
          border: 1px solid rgba(34, 197, 94, 0.4);
          color: #86efac;
        }
        .oct-status.err {
          background: rgba(239, 68, 68, 0.14);
          border: 1px solid rgba(239, 68, 68, 0.4);
          color: #fca5a5;
        }
        .oct-footer {
          padding: 13px 18px;
          border-top: 1px solid #1e293b;
          background: #0b1120;
          display: flex;
          gap: 9px;
        }
        .oct-btn-primary {
          flex: 1;
          padding: 9px 14px;
          border-radius: 8px;
          border: none;
          background: linear-gradient(135deg, #0284c7 0%, #2563eb 100%);
          color: #ffffff;
          font-size: 13px;
          font-weight: 700;
          cursor: pointer;
        }
        .oct-btn-primary:hover {
          filter: brightness(1.08);
        }
        .oct-btn-primary:disabled,
        .oct-btn-stop:disabled {
          opacity: 0.55;
          cursor: not-allowed;
        }
        .oct-btn-stop {
          padding: 9px 12px;
          border-radius: 8px;
          border: 1px solid rgba(244, 63, 94, 0.45);
          background: rgba(244, 63, 94, 0.12);
          color: #fda4af;
          font-size: 12.5px;
          font-weight: 600;
          cursor: pointer;
        }
        .oct-btn-stop:hover {
          background: rgba(244, 63, 94, 0.22);
        }
      </style>

      <button type="button" class="oct-badge" id="oct-floating-badge">
        <span class="oct-badge-dot"></span>
        <span id="oct-badge-label">🐙 Octopus 发现 0 台算力实例</span>
      </button>

      <div class="oct-backdrop" id="oct-backdrop"></div>

      <aside class="oct-drawer" id="oct-drawer" role="dialog" aria-label="Octopus 算力节点配置">
        <div class="oct-header">
          <div class="oct-title-wrap">
            <div class="oct-title">🐙 Octopus 算力导入与计费防漏</div>
            <div class="oct-subtitle">
              <span class="oct-conn-pill" id="oct-conn-pill">检测本机桥接...</span>
              <span id="oct-burn-label">总速率: ¥0.00/h</span>
            </div>
          </div>
          <div class="oct-header-actions">
            <button type="button" class="oct-icon-btn" id="oct-toggle-cfg" title="配置本机 Bridge 端口与配对令牌">⚙️ 桥接</button>
            <button type="button" class="oct-icon-btn" id="oct-close-btn" title="关闭面板">✕</button>
          </div>
        </div>

        <div class="oct-body">
          <div class="oct-config-box" id="oct-config-box">
            <div class="oct-section-label">本机 Bridge 配对设置 (127.0.0.1)</div>
            <div class="oct-grid-2">
              <div class="oct-field">
                <label for="oct-cfg-port">Bridge 端口</label>
                <input type="number" id="oct-cfg-port" value="27182" min="1" max="65535" />
              </div>
              <div class="oct-field">
                <label for="oct-cfg-token">Pairing Token</label>
                <input type="password" id="oct-cfg-token" placeholder="粘贴 Octopus 配对令牌" autocomplete="off" />
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <span class="oct-hint">Token 仅保存在浏览器扩展本地存储，网页 DOM 不可见。</span>
              <button type="button" class="oct-icon-btn" id="oct-save-cfg-btn" style="border-color:#38bdf8;color:#38bdf8;white-space:nowrap;">保存并连接</button>
            </div>
          </div>

          <div>
            <div class="oct-section-label" style="margin-bottom:6px;">当前页面检测到的 SSH 实例</div>
            <div class="oct-chips" id="oct-instance-chips"></div>
          </div>

          <div id="oct-status-banner" class="oct-status"></div>

          <div class="oct-grid-2">
            <div class="oct-field">
              <label for="oct-node-id">节点标识 (node_id)</label>
              <input type="text" id="oct-node-id" class="oct-mono" placeholder="autodl-westb-38122" />
            </div>
            <div class="oct-field">
              <label for="oct-project">项目归属 (project)</label>
              <input type="text" id="oct-project" value="default" placeholder="default" />
            </div>
          </div>

          <div class="oct-field">
            <label for="oct-ssh-cmd">SSH 登录指令</label>
            <input type="text" id="oct-ssh-cmd" class="oct-mono" placeholder="ssh -p 38122 root@connect.westb.seetacloud.com" />
          </div>

          <div class="oct-field">
            <label for="oct-password">SSH 密码 (可选，密钥登录可留空)</label>
            <input type="password" id="oct-password" placeholder="粘贴平台复制的登录密码" autocomplete="new-password" />
            <span class="oct-hint">🔒 仅经本机 127.0.0.1 桥接写入 ~/.env (0600)，绝不写入明文 JSON 或对话上下文。</span>
          </div>

          <div class="oct-field">
            <label for="oct-workdir">默认工作目录 (workdir)</label>
            <input type="text" id="oct-workdir" class="oct-mono" placeholder="/root/autodl-tmp" />
          </div>

          <div class="oct-grid-2">
            <div class="oct-field">
              <label for="oct-rate">每小时单价</label>
              <input type="number" id="oct-rate" step="0.01" min="0" placeholder="2.48" />
            </div>
            <div class="oct-field">
              <label for="oct-currency">币种 (Currency)</label>
              <select id="oct-currency">
                <option value="CNY">CNY (￥ 人民币)</option>
                <option value="USD">USD ($ 美元)</option>
              </select>
            </div>
          </div>

          <div class="oct-grid-2">
            <div class="oct-field">
              <label for="oct-billing-mode">计费模式</label>
              <select id="oct-billing-mode">
                <option value="per_instance">整机计费 (per_instance)</option>
                <option value="per_gpu">按卡计费 (per_gpu)</option>
              </select>
            </div>
            <div class="oct-field">
              <label for="oct-budget">预算上限 (可选)</label>
              <input type="number" id="oct-budget" step="0.5" min="0" placeholder="例如 50.00" />
            </div>
          </div>

          <div class="oct-grid-2">
            <div class="oct-field">
              <label for="oct-gpu-model">GPU 型号</label>
              <input type="text" id="oct-gpu-model" placeholder="RTX 4090" />
            </div>
            <div class="oct-field">
              <label for="oct-gpu-count">GPU 数量</label>
              <input type="number" id="oct-gpu-count" min="1" step="1" value="1" />
            </div>
          </div>

          <div class="oct-checks">
            <label class="oct-check-row">
              <input type="checkbox" id="oct-start-billing" checked />
              <span>导入后立即开启实时计费追踪 (start_billing)</span>
            </label>
            <label class="oct-check-row">
              <input type="checkbox" id="oct-auto-shutdown" />
              <span>GPU 空闲超时自动关机止损 (auto_shutdown_on_idle)</span>
            </label>
          </div>
        </div>

        <div class="oct-footer">
          <button type="button" class="oct-btn-primary" id="oct-enroll-btn">🐙 同步至 Antigravity Octopus</button>
          <button type="button" class="oct-btn-stop" id="oct-stop-billing-btn">停止该节点计费</button>
        </div>
      </aside>
    `;
      badgeEl = shadowRoot.getElementById("oct-floating-badge");
      drawerBackdropEl = shadowRoot.getElementById("oct-backdrop");
      drawerEl = shadowRoot.getElementById("oct-drawer");
      badgeEl.addEventListener("click", () => {
        if (!selectedKey && instancesByKey.size > 0) {
          selectedKey = instancesByKey.keys().next().value;
        }
        openDrawerForKey(selectedKey);
      });
      drawerBackdropEl.addEventListener("click", closeDrawer);
      shadowRoot.getElementById("oct-close-btn").addEventListener("click", closeDrawer);
      shadowRoot.getElementById("oct-toggle-cfg").addEventListener("click", () => {
        configExpanded = !configExpanded;
        syncConfigPanelVisibility();
      });
      shadowRoot.getElementById("oct-save-cfg-btn").addEventListener("click", handleSaveBridgeConfig);
      shadowRoot.getElementById("oct-enroll-btn").addEventListener("click", handleEnrollSubmit);
      shadowRoot.getElementById("oct-stop-billing-btn").addEventListener("click", handleStopBilling);
      shadowRoot.getElementById("oct-ssh-cmd").addEventListener("change", (e) => {
        const parsed = parseSshCommand(e.target.value || "");
        if (!parsed) {
          return;
        }
        const provider = detectProvider(parsed, { pageUrl: window.location.href });
        const nodeIdInput = shadowRoot.getElementById("oct-node-id");
        const workdirInput = shadowRoot.getElementById("oct-workdir");
        if (!nodeIdInput.value.trim()) {
          nodeIdInput.value = suggestNodeId(parsed, provider);
        }
        if (!workdirInput.value.trim()) {
          workdirInput.value = defaultWorkdirForProvider(provider);
        }
      });
    }
    function showStatusBanner(kind, message) {
      if (!shadowRoot) {
        return;
      }
      const el = shadowRoot.getElementById("oct-status-banner");
      if (!message) {
        el.className = "oct-status";
        el.textContent = "";
        return;
      }
      el.className = `oct-status show ${kind === "ok" ? "ok" : "err"}`;
      el.textContent = message;
    }
    function syncConfigPanelVisibility() {
      if (!shadowRoot) {
        return;
      }
      const box = shadowRoot.getElementById("oct-config-box");
      box.classList.toggle("open", configExpanded);
    }
    function updateFloatingBadge() {
      ensureShadowUi();
      const count = instancesByKey.size;
      const label = shadowRoot.getElementById("oct-badge-label");
      label.textContent = `🐙 Octopus 发现 ${count} 台算力实例`;
      badgeEl.style.display = count > 0 && !drawerOpen ? "inline-flex" : "none";
    }
    function populateFormFromInstance(inst) {
      if (!shadowRoot || !inst) {
        return;
      }
      shadowRoot.getElementById("oct-node-id").value = inst.nodeId || "";
      shadowRoot.getElementById("oct-ssh-cmd").value = inst.sshCommand || "";
      shadowRoot.getElementById("oct-workdir").value = inst.workdir || "";
      shadowRoot.getElementById("oct-rate").value = inst.hourlyRate ? String(inst.hourlyRate) : "";
      shadowRoot.getElementById("oct-currency").value = inst.currency || "CNY";
      shadowRoot.getElementById("oct-gpu-model").value = inst.gpuModel || "";
      shadowRoot.getElementById("oct-gpu-count").value = String(inst.gpuCount || 1);
    }
    function renderInstanceChips() {
      if (!shadowRoot) {
        return;
      }
      const wrap = shadowRoot.getElementById("oct-instance-chips");
      wrap.innerHTML = "";
      if (instancesByKey.size === 0) {
        const empty = document.createElement("div");
        empty.className = "oct-hint";
        empty.textContent = "暂未在页面中检测到 SSH 命令，可直接下方手动粘贴。";
        wrap.appendChild(empty);
        return;
      }
      for (const inst of instancesByKey.values()) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `oct-chip ${inst.key === selectedKey ? "active" : ""}`;
        const top = document.createElement("div");
        top.className = "oct-chip-top";
        const leftSpan = document.createElement("span");
        const gpuBadge = inst.gpuModel ? ` · ${inst.gpuModel}×${inst.gpuCount}` : "";
        leftSpan.textContent = `${inst.nodeId}${gpuBadge}`;
        const tag = document.createElement("span");
        tag.className = "oct-tag";
        const sym = inst.currency === "USD" ? "$" : "¥";
        tag.textContent = inst.hourlyRate ? `${inst.provider.toUpperCase()} · ${sym}${inst.hourlyRate}/h` : inst.provider.toUpperCase();
        top.append(leftSpan, tag);
        const meta = document.createElement("div");
        meta.className = "oct-chip-meta";
        meta.textContent = inst.sshCommand;
        btn.append(top, meta);
        btn.addEventListener("click", () => {
          selectedKey = inst.key;
          populateFormFromInstance(inst);
          renderInstanceChips();
          showStatusBanner("", "");
        });
        wrap.appendChild(btn);
      }
    }
    async function refreshBridgeStatus() {
      if (!shadowRoot) {
        return;
      }
      const cfgRes = await sendBgMessage({ type: "OCTOPUS_GET_CONFIG" });
      if (cfgRes.ok) {
        bridgeState.port = cfgRes.port;
        bridgeState.hasToken = cfgRes.hasToken;
        shadowRoot.getElementById("oct-cfg-port").value = String(cfgRes.port);
      }
      const pill = shadowRoot.getElementById("oct-conn-pill");
      const burnLabel = shadowRoot.getElementById("oct-burn-label");
      if (!bridgeState.hasToken) {
        bridgeState.connected = false;
        pill.className = "oct-conn-pill warn";
        pill.textContent = "需配置配对 Token";
        configExpanded = true;
        syncConfigPanelVisibility();
        return;
      }
      const statusRes = await sendBgMessage({ type: "OCTOPUS_GET_STATUS" });
      if (statusRes.ok) {
        const norm = normalizeBridgeStatus(statusRes.data);
        bridgeState.connected = true;
        bridgeState.burnSummary = norm.burnSummary;
        bridgeState.activeNodeIds = norm.activeNodeIds;
        pill.className = "oct-conn-pill ok";
        pill.textContent = `已连接 :${bridgeState.port}`;
        burnLabel.textContent = `总速率: ${norm.burnSummary}`;
      } else {
        bridgeState.connected = false;
        pill.className = "oct-conn-pill warn";
        pill.textContent = statusRes.needsToken ? "Token 未授权" : "Bridge 离线";
        if (statusRes.needsToken) {
          configExpanded = true;
          syncConfigPanelVisibility();
        }
      }
    }
    async function handleSaveBridgeConfig() {
      const portVal = shadowRoot.getElementById("oct-cfg-port").value;
      const tokenInput = shadowRoot.getElementById("oct-cfg-token");
      const res = await sendBgMessage({
        type: "OCTOPUS_SAVE_CONFIG",
        port: portVal,
        token: tokenInput.value
      });
      tokenInput.value = "";
      if (res.ok) {
        configExpanded = false;
        syncConfigPanelVisibility();
        await refreshBridgeStatus();
        showStatusBanner("ok", `✅ 已保存本机 Bridge 配置 (127.0.0.1:${res.port})`);
      } else {
        showStatusBanner("err", res.error || "保存 Bridge 配置失败");
      }
    }
    async function handleEnrollSubmit() {
      const btn = shadowRoot.getElementById("oct-enroll-btn");
      const pwdInput = shadowRoot.getElementById("oct-password");
      const hadPassword = Boolean(pwdInput.value);
      const startBilling = shadowRoot.getElementById("oct-start-billing").checked;
      let payload;
      try {
        const currentInst = instancesByKey.get(selectedKey);
        payload = buildEnrollPayload(
          {
            node_id: shadowRoot.getElementById("oct-node-id").value,
            ssh_command: shadowRoot.getElementById("oct-ssh-cmd").value,
            password: pwdInput.value,
            workdir: shadowRoot.getElementById("oct-workdir").value,
            hourly_rate: shadowRoot.getElementById("oct-rate").value,
            currency: shadowRoot.getElementById("oct-currency").value,
            billing_mode: shadowRoot.getElementById("oct-billing-mode").value,
            budget_limit: shadowRoot.getElementById("oct-budget").value,
            project: shadowRoot.getElementById("oct-project").value,
            gpu_model: shadowRoot.getElementById("oct-gpu-model").value,
            gpu_count: shadowRoot.getElementById("oct-gpu-count").value,
            auto_shutdown_on_idle: shadowRoot.getElementById("oct-auto-shutdown").checked,
            start_billing: startBilling,
            provider: currentInst?.provider || "auto"
          },
          { pageUrl: window.location.href }
        );
      } catch (err) {
        showStatusBanner("err", err instanceof Error ? err.message : String(err));
        return;
      }
      btn.disabled = true;
      btn.textContent = "同步中...";
      showStatusBanner("", "");
      const res = await sendBgMessage({
        type: "OCTOPUS_ENROLL_NODE",
        payload
      });
      btn.disabled = false;
      btn.textContent = "🐙 同步至 Antigravity Octopus";
      if (res.ok) {
        pwdInput.value = "";
        shadowRoot.getElementById("oct-node-id").value = payload.node_id;
        const pwdNote = hadPassword ? "密码已安全存入本机 ~/.env" : "密钥认证已绑定";
        const billNote = startBilling ? "计费已开启" : "计费待命";
        showStatusBanner(
          "ok",
          `✅ 已同步至 Antigravity Octopus！${pwdNote}，${billNote} (${payload.node_id})`
        );
        await refreshBridgeStatus();
      } else {
        if (res.needsToken) {
          configExpanded = true;
          syncConfigPanelVisibility();
        }
        showStatusBanner("err", `❌ 导入失败: ${res.error || "请检查本机 Bridge 连接与 Token"}`);
      }
    }
    async function handleStopBilling() {
      const nodeId = shadowRoot.getElementById("oct-node-id").value.trim();
      if (!nodeId) {
        showStatusBanner("err", "请先选择或填写需要停止计费的 node_id");
        return;
      }
      const stopBtn = shadowRoot.getElementById("oct-stop-billing-btn");
      stopBtn.disabled = true;
      const res = await sendBgMessage({
        type: "OCTOPUS_STOP_BILLING",
        node_id: nodeId
      });
      stopBtn.disabled = false;
      if (res.ok) {
        showStatusBanner("ok", `⏹ 已停止节点 ${nodeId} 的实时计费会话`);
        await refreshBridgeStatus();
      } else {
        showStatusBanner("err", `❌ 停止计费失败: ${res.error || "未知错误"}`);
      }
    }
    function openDrawerForKey(key) {
      ensureShadowUi();
      if (key && instancesByKey.has(key)) {
        selectedKey = key;
      } else if (!selectedKey && instancesByKey.size > 0) {
        selectedKey = instancesByKey.keys().next().value;
      }
      drawerOpen = true;
      drawerBackdropEl.style.display = "block";
      drawerEl.style.display = "flex";
      badgeEl.style.display = "none";
      renderInstanceChips();
      const activeInst = instancesByKey.get(selectedKey);
      if (activeInst) {
        populateFormFromInstance(activeInst);
      }
      showStatusBanner("", "");
      refreshBridgeStatus();
    }
    function closeDrawer() {
      drawerOpen = false;
      if (drawerBackdropEl) {
        drawerBackdropEl.style.display = "none";
      }
      if (drawerEl) {
        drawerEl.style.display = "none";
      }
      updateFloatingBadge();
    }
    let debounceTimer = null;
    const observer = new MutationObserver((mutations) => {
      let relevant = false;
      for (const m of mutations) {
        const targetEl = m.target && m.target.nodeType === Node.ELEMENT_NODE ? m.target : m.target?.parentElement;
        if (targetEl && (targetEl.closest?.(`#${HOST_ID}`) || targetEl.closest?.("[data-octopus-ui]"))) {
          continue;
        }
        relevant = true;
        break;
      }
      if (!relevant) {
        return;
      }
      if (debounceTimer) {
        clearTimeout(debounceTimer);
      }
      debounceTimer = setTimeout(() => {
        scanDom();
      }, 400);
    });
    function init() {
      scanDom();
      if (document.body) {
        observer.observe(document.body, {
          childList: true,
          subtree: true,
          characterData: true
        });
      }
    }
    window.__OCTOPUS_RESCAN__ = () => {
      scanDom();
      if (instancesByKey.size > 0) {
        openDrawerForKey(selectedKey);
      }
    };
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
      if (msg?.type === "OCTOPUS_OPEN_DRAWER") {
        scanDom();
        openDrawerForKey(selectedKey);
        sendResponse({ ok: true, count: instancesByKey.size });
        return false;
      }
      return false;
    });
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", init, { once: true });
    } else {
      init();
    }
  })();
})();
