/**
 * Octopus Cloud Compute Companion — Extension Popup Controller
 *
 * 1. Manages 127.0.0.1 Bridge Port + Pairing Token and displays live Fleet Burn Rate.
 * 2. Scans ANY active browser tab on-demand via chrome.scripting.executeScript.
 * 3. Displays registered Octopus nodes with one-click "停止计费" controls.
 */

import {
  parseSshCommand,
  suggestNodeId,
  extractInstances,
  buildEnrollPayload,
  normalizeBridgeStatus,
  resolveProviderProfiles,
  matchProviderFromProfiles,
  applyProviderProfile,
  groupNodesByProvider,
} from "./detector.mjs";

let scannedInstances = [];
let selectedScanIndex = -1;
let activeTabUrl = "";
let providerCatalog = resolveProviderProfiles([]);

function getProfileById(providerId) {
  const id = String(providerId || "custom").trim() || "custom";
  return (
    providerCatalog.find((p) => p.provider_id === id) ||
    providerCatalog.find((p) => p.provider_id === "custom") ||
    resolveProviderProfiles([])[7]
  );
}

function ensureCurrencyOption(selectEl, currencyCode) {
  if (!selectEl) {
    return;
  }
  const code = String(currencyCode || "CNY")
    .trim()
    .toUpperCase();
  const exists = Array.from(selectEl.options).some((opt) => opt.value === code);
  if (!exists) {
    const opt = document.createElement("option");
    opt.value = code;
    opt.textContent = code;
    selectEl.appendChild(opt);
  }
  selectEl.value = code;
}

function ensureProviderOption(providerId, displayName) {
  const selectEl = document.getElementById("f-provider");
  if (!selectEl) {
    return;
  }
  const id = String(providerId || "custom").trim() || "custom";
  const exists = Array.from(selectEl.options).some((opt) => opt.value === id);
  if (!exists) {
    const opt = document.createElement("option");
    opt.value = id;
    opt.textContent = `${displayName || id} (${id})`;
    selectEl.appendChild(opt);
  }
}

function renderProviderOptions() {
  const selectEl = document.getElementById("f-provider");
  if (!selectEl) {
    return;
  }
  const prevValue = selectEl.value;
  selectEl.innerHTML = "";
  for (const profile of providerCatalog) {
    const opt = document.createElement("option");
    opt.value = profile.provider_id;
    opt.textContent = `${profile.display_name} (${profile.provider_id})`;
    selectEl.appendChild(opt);
  }
  if (prevValue && Array.from(selectEl.options).some((o) => o.value === prevValue)) {
    selectEl.value = prevValue;
  }
}

function sendBg(payload) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(payload, (res) => {
      if (chrome.runtime.lastError) {
        resolve({ ok: false, error: chrome.runtime.lastError.message });
        return;
      }
      resolve(res || { ok: false, error: "后台服务无响应" });
    });
  });
}

function showBanner(kind, text) {
  const el = document.getElementById("global-banner");
  if (!text) {
    el.className = "banner";
    el.textContent = "";
    return;
  }
  el.className = `banner show ${kind === "ok" ? "ok" : "err"}`;
  el.textContent = text;
}

function setConnIndicator(state, text) {
  const pill = document.getElementById("conn-pill");
  const label = document.getElementById("conn-text");
  pill.className = `status-pill ${state}`;
  label.textContent = text;
}

function renderRegisteredNodes(normalized) {
  const listEl = document.getElementById("nodes-list");
  const countEl = document.getElementById("nodes-count-label");
  listEl.innerHTML = "";

  const nodes = normalized.nodes || [];
  countEl.textContent = `${nodes.length} 台`;

  if (nodes.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-hint";
    empty.textContent = "暂无已注册节点，扫描网页或手动添加即可纳管";
    listEl.appendChild(empty);
    return;
  }

  const groups = groupNodesByProvider(nodes, providerCatalog);

  for (const group of groups) {
    const groupEl = document.createElement("div");
    groupEl.className = "provider-group";
    groupEl.setAttribute("data-provider-group", group.provider_id);

    const headEl = document.createElement("div");
    headEl.className = "provider-group-head";

    const titleWrap = document.createElement("div");
    titleWrap.className = "provider-group-title";
    const nameSpan = document.createElement("span");
    nameSpan.textContent = group.display_name;
    const idTag = document.createElement("span");
    idTag.className = "mini-tag";
    idTag.textContent = group.provider_id;
    titleWrap.append(nameSpan, idTag);

    const activeCountInGroup = group.nodes.filter((n) =>
      normalized.activeNodeIds.has(n.node_id)
    ).length;
    const countSpan = document.createElement("span");
    countSpan.className = "provider-group-count";
    countSpan.textContent =
      activeCountInGroup > 0
        ? `${activeCountInGroup} 计费中 / ${group.nodes.length} 台`
        : `${group.nodes.length} 台`;

    headEl.append(titleWrap, countSpan);

    const itemsWrap = document.createElement("div");
    itemsWrap.className = "provider-group-items";

    for (const node of group.nodes) {
      const nodeId = node.node_id || "unknown";
      const isBilling = normalized.activeNodeIds.has(nodeId);
      const activeSess = normalized.activeSessionByNode.get(nodeId);
      const cp = node.cost_policy || {};
      const rate = Number(activeSess?.hourly_rate ?? cp.hourly_rate ?? node.hourly_rate ?? 0);
      const currency = String(
        activeSess?.currency ?? cp.currency ?? node.currency ?? "CNY"
      ).toUpperCase();
      const sym = currency === "USD" ? "$" : currency === "CNY" ? "¥" : `${currency} `;

      const row = document.createElement("div");
      row.className = "node-item";

      const info = document.createElement("div");
      info.className = "node-info";

      const title = document.createElement("div");
      title.className = "node-name";
      title.textContent = nodeId;

      const visTag = document.createElement("span");
      visTag.className = "mini-tag";
      visTag.textContent = node.visibility === "private" ? "🔒 private" : "🌐 public";
      title.appendChild(visTag);

      if (isBilling) {
        const billTag = document.createElement("span");
        billTag.className = "mini-tag billing";
        billTag.textContent = rate > 0 ? `计费中 ${sym}${rate}/h` : "计费中";
        title.appendChild(billTag);
      }

      const sub = document.createElement("div");
      sub.className = "node-sub mono";
      sub.textContent = `${node.user || "root"}@${node.host || "?"}:${node.port || 22}`;

      info.append(title, sub);
      row.appendChild(info);

      const stopBtn = document.createElement("button");
      stopBtn.type = "button";
      stopBtn.className = "btn-stop";
      stopBtn.textContent = isBilling ? "停止计费" : "已停计费";
      stopBtn.disabled = !isBilling;
      stopBtn.addEventListener("click", async () => {
        stopBtn.disabled = true;
        stopBtn.textContent = "处理中...";
        const res = await sendBg({
          type: "OCTOPUS_STOP_BILLING",
          node_id: nodeId,
          session_id: activeSess?.session_id,
        });
        if (res.ok) {
          showBanner("ok", `⏹ 已停止节点 ${nodeId} 的计费会话`);
          await refreshStatus();
        } else {
          stopBtn.disabled = false;
          stopBtn.textContent = "停止计费";
          showBanner("err", `停止计费失败: ${res.error || "未知错误"}`);
        }
      });

      row.appendChild(stopBtn);
      itemsWrap.appendChild(row);
    }

    groupEl.append(headEl, itemsWrap);
    listEl.appendChild(groupEl);
  }
}

async function refreshStatus() {
  const res = await sendBg({ type: "OCTOPUS_GET_STATUS" });
  const burnEl = document.getElementById("fleet-burn");

  if (res.ok) {
    const norm = normalizeBridgeStatus(res.data);
    providerCatalog = resolveProviderProfiles(norm.providers);
    renderProviderOptions();
    setConnIndicator("ok", `已连接 :${res.port}`);
    burnEl.textContent = norm.burnSummary;
    renderRegisteredNodes(norm);
    return;
  }

  providerCatalog = resolveProviderProfiles([]);
  renderProviderOptions();

  burnEl.textContent = "¥0.00/h";
  if (res.needsToken) {
    setConnIndicator("warn", "需配置 Token");
  } else {
    setConnIndicator("err", "Bridge 未连接");
  }
}

async function loadInitialConfig() {
  renderProviderOptions();
  const cfg = await sendBg({ type: "OCTOPUS_GET_CONFIG" });
  if (cfg.ok) {
    const port = cfg.port || 27182;
    document.getElementById("bridge-port").value = String(port);
    const consoleLink = document.getElementById("open-web-console-btn");
    if (consoleLink) {
      consoleLink.href = `http://127.0.0.1:${port}/`;
    }
    if (cfg.token) {
      document.getElementById("pairing-token").value = cfg.token;
    }
  }
  await refreshStatus();
}

function applyProviderTemplateToForm(providerId) {
  const profile = getProfileById(providerId);
  const workdirEl = document.getElementById("f-workdir");
  const currencyEl = document.getElementById("f-currency");
  const billingModeEl = document.getElementById("f-billing-mode");
  const autoShutdownEl = document.getElementById("f-auto-shutdown");
  const rateEl = document.getElementById("f-rate");
  const nodeIdEl = document.getElementById("f-node-id");
  const sshCmdEl = document.getElementById("f-ssh-cmd");

  workdirEl.value = profile.default_workdir;
  ensureCurrencyOption(currencyEl, profile.default_currency);
  billingModeEl.value = profile.default_billing_mode;
  autoShutdownEl.checked = Boolean(profile.default_auto_shutdown_on_idle);

  const currentRate = Number.parseFloat(rateEl.value);
  if (
    (!rateEl.value.trim() || !Number.isFinite(currentRate) || currentRate <= 0) &&
    profile.default_hourly_rate > 0
  ) {
    rateEl.value = String(profile.default_hourly_rate);
  }

  const activeScan = scannedInstances[selectedScanIndex];
  const parsed = parseSshCommand(sshCmdEl.value || activeScan?.sshCommand || "");
  if (parsed) {
    const prevSuggested = activeScan ? suggestNodeId(parsed, activeScan.provider) : "";
    if (!nodeIdEl.value.trim() || nodeIdEl.value.trim() === prevSuggested) {
      nodeIdEl.value = suggestNodeId(parsed, profile.provider_id);
    }
  }

  if (activeScan) {
    activeScan.provider = profile.provider_id;
    activeScan.workdir = workdirEl.value;
    activeScan.currency = currencyEl.value;
    activeScan.billing_mode = billingModeEl.value;
    activeScan.auto_shutdown_on_idle = autoShutdownEl.checked;
    activeScan.role = profile.default_role;
    const updatedRate = Number.parseFloat(rateEl.value);
    if (Number.isFinite(updatedRate) && updatedRate >= 0) {
      activeScan.hourlyRate = updatedRate;
    }
    if (nodeIdEl.value.trim()) {
      activeScan.nodeId = nodeIdEl.value.trim();
    }
    renderScannedList();
  }
}

function populateEnrollForm(inst) {
  document.getElementById("enroll-panel").classList.add("open");
  if (!inst) {
    return;
  }
  const providerId = inst.provider || "custom";
  const profile = getProfileById(providerId);
  ensureProviderOption(providerId, profile?.display_name || providerId);
  document.getElementById("f-provider").value = providerId;
  document.getElementById("f-node-id").value = inst.nodeId || "";
  document.getElementById("f-ssh-cmd").value = inst.sshCommand || "";
  document.getElementById("f-workdir").value = inst.workdir || profile.default_workdir || "";
  document.getElementById("f-rate").value = inst.hourlyRate ? String(inst.hourlyRate) : "";
  ensureCurrencyOption(
    document.getElementById("f-currency"),
    inst.currency || profile.default_currency || "CNY"
  );
  document.getElementById("f-billing-mode").value =
    inst.billing_mode || profile.default_billing_mode || "per_instance";
  document.getElementById("f-auto-shutdown").checked = Boolean(
    inst.auto_shutdown_on_idle ?? profile.default_auto_shutdown_on_idle
  );
  document.getElementById("f-gpu-model").value = inst.gpuModel || "";
  document.getElementById("f-gpu-count").value = String(inst.gpuCount || 1);
}

function renderScannedList() {
  const wrap = document.getElementById("detected-container");
  wrap.innerHTML = "";

  for (let i = 0; i < scannedInstances.length; i++) {
    const inst = scannedInstances[i];
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `detected-chip ${i === selectedScanIndex ? "active" : ""}`;

    const top = document.createElement("div");
    top.className = "detected-chip-top";
    const sym =
      inst.currency === "USD" ? "$" : inst.currency === "CNY" ? "¥" : `${inst.currency} `;
    const gpuStr = inst.gpuModel ? ` · ${inst.gpuModel}×${inst.gpuCount}` : "";
    const providerLabel = getProfileById(inst.provider)?.display_name || inst.provider.toUpperCase();
    top.innerHTML = `<span></span><span class="mini-tag"></span>`;
    top.firstChild.textContent = `${inst.nodeId}${gpuStr}`;
    top.lastChild.textContent = inst.hourlyRate
      ? `${providerLabel} ${sym}${inst.hourlyRate}/h`
      : providerLabel;

    const cmd = document.createElement("div");
    cmd.className = "detected-chip-cmd mono";
    cmd.textContent = inst.sshCommand;

    btn.append(top, cmd);
    btn.addEventListener("click", () => {
      selectedScanIndex = i;
      renderScannedList();
      populateEnrollForm(inst);
    });
    wrap.appendChild(btn);
  }
}

async function handleScanActiveTab() {
  showBanner("", "");
  const btn = document.getElementById("scan-tab-btn");
  btn.disabled = true;
  btn.textContent = "正在扫描当前标签页...";

  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id) {
      throw new Error("未找到当前活动标签页");
    }
    if (
      tab.url &&
      (tab.url.startsWith("chrome://") ||
        tab.url.startsWith("edge://") ||
        tab.url.startsWith("chrome-extension://") ||
        tab.url.startsWith("about:"))
    ) {
      throw new Error("浏览器内部系统页面不支持脚本扫描，请切换到云算力控制台或文档页");
    }

    const injected = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => {
        const chunks = [];
        if (document.body && document.body.innerText) {
          chunks.push(document.body.innerText);
        }
        const inputs = document.querySelectorAll("input, textarea");
        for (const el of inputs) {
          const val = el.value || el.getAttribute("value") || "";
          if (val && val.includes("ssh")) {
            chunks.push(val);
          }
        }
        return {
          url: window.location.href,
          text: chunks.join("\n"),
        };
      },
    });

    const pageData = injected?.[0]?.result;
    activeTabUrl = pageData?.url || tab.url || "";
    scannedInstances = extractInstances(pageData?.text || "", {
      pageUrl: activeTabUrl,
      providers: providerCatalog,
    });

    if (scannedInstances.length === 0) {
      selectedScanIndex = -1;
      renderScannedList();
      document.getElementById("enroll-panel").classList.add("open");
      showBanner("err", "未在当前标签页发现 SSH 命令，可在下方表单手动粘贴");
    } else {
      selectedScanIndex = 0;
      renderScannedList();
      populateEnrollForm(scannedInstances[0]);
      showBanner("ok", `🎯 发现 ${scannedInstances.length} 台 SSH 算力实例，核对参数后即可一键导入`);
    }
  } catch (err) {
    document.getElementById("enroll-panel").classList.add("open");
    showBanner("err", `扫描失败: ${err instanceof Error ? err.message : String(err)}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "🔍 扫描当前标签页 SSH 实例";
  }
}

async function handleEnrollSubmit() {
  const submitBtn = document.getElementById("submit-enroll-btn");
  const pwdEl = document.getElementById("f-password");
  const hadPwd = Boolean(pwdEl.value);
  const startBilling = document.getElementById("f-start-billing").checked;

  let payload;
  try {
    const activeScan = scannedInstances[selectedScanIndex];
    const selectedProvider =
      document.getElementById("f-provider").value || activeScan?.provider || "auto";
    const selectedProfile = getProfileById(selectedProvider);
    payload = buildEnrollPayload(
      {
        node_id: document.getElementById("f-node-id").value,
        ssh_command: document.getElementById("f-ssh-cmd").value,
        password: pwdEl.value,
        workdir: document.getElementById("f-workdir").value,
        hourly_rate: document.getElementById("f-rate").value,
        currency: document.getElementById("f-currency").value,
        billing_mode: document.getElementById("f-billing-mode").value,
        budget_limit: document.getElementById("f-budget").value,
        project: document.getElementById("f-project").value,
        gpu_model: document.getElementById("f-gpu-model").value,
        gpu_count: document.getElementById("f-gpu-count").value,
        start_billing: startBilling,
        auto_shutdown_on_idle: document.getElementById("f-auto-shutdown").checked,
        visibility: document.getElementById("f-visibility")?.value || "public",
        workspace_id: document.getElementById("f-workspace-id")?.value || "",
        provider: selectedProvider,
        role: selectedProfile?.default_role,
      },
      { pageUrl: activeTabUrl, providers: providerCatalog }
    );
  } catch (err) {
    showBanner("err", err instanceof Error ? err.message : String(err));
    return;
  }

  submitBtn.disabled = true;
  submitBtn.textContent = "正在同步至 Octopus...";

  const res = await sendBg({
    type: "OCTOPUS_ENROLL_NODE",
    payload,
  });

  submitBtn.disabled = false;
  submitBtn.textContent = "🐙 立即导入至 Octopus";

  if (res.ok) {
    pwdEl.value = "";
    document.getElementById("f-node-id").value = payload.node_id;
    const pwdMsg = hadPwd ? "密码已安全存入本机 ~/.env" : "密钥认证已绑定";
    const billMsg = startBilling ? "计费已开启" : "计费待命";
    showBanner("ok", `✅ 已同步至 Antigravity Octopus！${pwdMsg}，${billMsg}`);
    await refreshStatus();
  } else {
    showBanner("err", `❌ 导入失败: ${res.error || "请检查 Bridge 端口与 Token"}`);
  }
}

document.getElementById("save-bridge-btn").addEventListener("click", async () => {
  const port = document.getElementById("bridge-port").value;
  const token = document.getElementById("pairing-token").value;
  const res = await sendBg({
    type: "OCTOPUS_SAVE_CONFIG",
    port,
    token,
    clearToken: token.trim() === "",
  });
  if (res.ok) {
    showBanner("ok", `✅ 已保存 Bridge 设置 (127.0.0.1:${res.port})`);
    await refreshStatus();
  } else {
    showBanner("err", res.error || "保存设置失败");
  }
});

document.getElementById("refresh-status-btn").addEventListener("click", () => {
  showBanner("", "");
  refreshStatus();
});

document.getElementById("open-web-console-btn").addEventListener("click", async (e) => {
  e.preventDefault();
  const rawPort = Number.parseInt(document.getElementById("bridge-port").value || "27182", 10);
  const port = Number.isInteger(rawPort) && rawPort >= 1 && rawPort <= 65535 ? rawPort : 27182;
  let token = (document.getElementById("pairing-token").value || "").trim();
  if (!token) {
    const cfg = await sendBg({ type: "OCTOPUS_GET_CONFIG" });
    if (cfg?.ok && cfg.token) {
      token = String(cfg.token).trim();
    }
  }
  const baseUrl = `http://127.0.0.1:${port}/`;
  const targetUrl = token ? `${baseUrl}?token=${encodeURIComponent(token)}` : baseUrl;
  if (typeof chrome !== "undefined" && chrome.tabs?.create) {
    await chrome.tabs.create({ url: targetUrl });
  } else {
    window.open(targetUrl, "_blank", "noopener");
  }
});

document.getElementById("manual-toggle-btn").addEventListener("click", () => {
  document.getElementById("enroll-panel").classList.toggle("open");
});

document.getElementById("scan-tab-btn").addEventListener("click", handleScanActiveTab);
document.getElementById("submit-enroll-btn").addEventListener("click", handleEnrollSubmit);

document.getElementById("f-provider").addEventListener("change", (e) => {
  applyProviderTemplateToForm(e.target.value);
});

document.getElementById("f-ssh-cmd").addEventListener("change", (e) => {
  const parsed = parseSshCommand(e.target.value || "");
  if (!parsed) {
    return;
  }
  const matched = matchProviderFromProfiles(parsed, {
    pageUrl: activeTabUrl,
    providers: providerCatalog,
  });
  ensureProviderOption(matched.provider_id, matched.display_name);
  document.getElementById("f-provider").value = matched.provider_id;
  applyProviderTemplateToForm(matched.provider_id);
  const nodeIdEl = document.getElementById("f-node-id");
  if (!nodeIdEl.value.trim()) {
    nodeIdEl.value = suggestNodeId(parsed, matched.provider_id);
  }
});

loadInitialConfig();
