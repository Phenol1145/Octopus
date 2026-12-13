/**
 * Octopus Cloud Compute Companion — Extension Popup Controller
 *
 * 1. Manages 127.0.0.1 Bridge Port + Pairing Token and displays live Fleet Burn Rate.
 * 2. Scans ANY active browser tab on-demand via chrome.scripting.executeScript.
 * 3. Displays registered Octopus nodes with one-click "停止计费" controls.
 */

import {
  parseSshCommand,
  detectProvider,
  defaultWorkdirForProvider,
  suggestNodeId,
  extractInstances,
  buildEnrollPayload,
  normalizeBridgeStatus,
} from "./detector.mjs";

let scannedInstances = [];
let selectedScanIndex = -1;
let activeTabUrl = "";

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

  for (const node of nodes) {
    const nodeId = node.node_id || "unknown";
    const isBilling = normalized.activeNodeIds.has(nodeId);
    const activeSess = normalized.activeSessionByNode.get(nodeId);
    const cp = node.cost_policy || {};
    const rate = Number(activeSess?.hourly_rate ?? cp.hourly_rate ?? node.hourly_rate ?? 0);
    const currency = String(activeSess?.currency ?? cp.currency ?? node.currency ?? "CNY").toUpperCase();
    const sym = currency === "USD" ? "$" : "¥";

    const row = document.createElement("div");
    row.className = "node-item";

    const info = document.createElement("div");
    info.className = "node-info";

    const title = document.createElement("div");
    title.className = "node-name";
    title.textContent = nodeId;

    const providerTag = document.createElement("span");
    providerTag.className = "mini-tag";
    providerTag.textContent = String(node.provider || "ssh").toUpperCase();
    title.appendChild(providerTag);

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
    listEl.appendChild(row);
  }
}

async function refreshStatus() {
  const res = await sendBg({ type: "OCTOPUS_GET_STATUS" });
  const burnEl = document.getElementById("fleet-burn");

  if (res.ok) {
    const norm = normalizeBridgeStatus(res.data);
    setConnIndicator("ok", `已连接 :${res.port}`);
    burnEl.textContent = norm.burnSummary;
    renderRegisteredNodes(norm);
    return;
  }

  burnEl.textContent = "¥0.00/h";
  if (res.needsToken) {
    setConnIndicator("warn", "需配置 Token");
  } else {
    setConnIndicator("err", "Bridge 未连接");
  }
}

async function loadInitialConfig() {
  const cfg = await sendBg({ type: "OCTOPUS_GET_CONFIG" });
  if (cfg.ok) {
    document.getElementById("bridge-port").value = String(cfg.port || 27182);
    if (cfg.token) {
      document.getElementById("pairing-token").value = cfg.token;
    }
  }
  await refreshStatus();
}

function populateEnrollForm(inst) {
  document.getElementById("enroll-panel").classList.add("open");
  if (!inst) {
    return;
  }
  document.getElementById("f-node-id").value = inst.nodeId || "";
  document.getElementById("f-ssh-cmd").value = inst.sshCommand || "";
  document.getElementById("f-workdir").value = inst.workdir || "";
  document.getElementById("f-rate").value = inst.hourlyRate ? String(inst.hourlyRate) : "";
  document.getElementById("f-currency").value = inst.currency || "CNY";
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
    const sym = inst.currency === "USD" ? "$" : "¥";
    const gpuStr = inst.gpuModel ? ` · ${inst.gpuModel}×${inst.gpuCount}` : "";
    top.innerHTML = `<span></span><span class="mini-tag"></span>`;
    top.firstChild.textContent = `${inst.nodeId}${gpuStr}`;
    top.lastChild.textContent = inst.hourlyRate
      ? `${inst.provider.toUpperCase()} ${sym}${inst.hourlyRate}/h`
      : inst.provider.toUpperCase();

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
        provider: activeScan?.provider || "auto",
      },
      { pageUrl: activeTabUrl }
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

document.getElementById("manual-toggle-btn").addEventListener("click", () => {
  document.getElementById("enroll-panel").classList.toggle("open");
});

document.getElementById("scan-tab-btn").addEventListener("click", handleScanActiveTab);
document.getElementById("submit-enroll-btn").addEventListener("click", handleEnrollSubmit);

document.getElementById("f-ssh-cmd").addEventListener("change", (e) => {
  const parsed = parseSshCommand(e.target.value || "");
  if (!parsed) {
    return;
  }
  const provider = detectProvider(parsed, { pageUrl: activeTabUrl });
  const nodeIdEl = document.getElementById("f-node-id");
  const workdirEl = document.getElementById("f-workdir");
  if (!nodeIdEl.value.trim()) {
    nodeIdEl.value = suggestNodeId(parsed, provider);
  }
  if (!workdirEl.value.trim()) {
    workdirEl.value = defaultWorkdirForProvider(provider);
  }
});

loadInitialConfig();
