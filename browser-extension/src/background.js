/**
 * Octopus Cloud Compute Companion — MV3 Background Service Worker
 *
 * Routes all 127.0.0.1 HTTP calls through the extension service worker to avoid
 * HTTPS->HTTP mixed-content blocks, third-party console CSP restrictions, and
 * Private Network Access (PNA) prompts, while keeping the pairing token out of
 * untrusted webpage DOM contexts.
 */

const DEFAULT_BRIDGE_PORT = 27182;
const STORAGE_PORT_KEY = "octopusBridgePort";
const STORAGE_TOKEN_KEY = "octopusPairingToken";
const REQUEST_TIMEOUT_MS = 6000;

function sanitizePort(rawPort) {
  const parsed = Number.parseInt(String(rawPort ?? DEFAULT_BRIDGE_PORT), 10);
  if (Number.isInteger(parsed) && parsed >= 1 && parsed <= 65535) {
    return parsed;
  }
  return DEFAULT_BRIDGE_PORT;
}

async function getBridgeConfig() {
  const stored = await chrome.storage.local.get([STORAGE_PORT_KEY, STORAGE_TOKEN_KEY]);
  return {
    port: sanitizePort(stored[STORAGE_PORT_KEY]),
    token: typeof stored[STORAGE_TOKEN_KEY] === "string" ? stored[STORAGE_TOKEN_KEY].trim() : "",
  };
}

async function saveBridgeConfig({ port, token, clearToken = false }) {
  const current = await getBridgeConfig();
  const nextPort = port !== undefined ? sanitizePort(port) : current.port;
  let nextToken = current.token;

  if (clearToken) {
    nextToken = "";
  } else if (typeof token === "string" && token.trim() !== "") {
    nextToken = token.trim();
  }

  await chrome.storage.local.set({
    [STORAGE_PORT_KEY]: nextPort,
    [STORAGE_TOKEN_KEY]: nextToken,
  });

  return {
    port: nextPort,
    hasToken: Boolean(nextToken),
  };
}

async function callLocalBridge(path, { method = "GET", body = undefined } = {}) {
  const { port, token } = await getBridgeConfig();
  const url = `http://127.0.0.1:${port}${path}`;

  const headers = {
    Accept: "application/json",
  };
  if (token) {
    headers["X-Octopus-Token"] = token;
  }
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  try {
    const response = await fetch(url, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });

    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { raw: text };
      }
    }

    if (!response.ok) {
      const errMsg =
        data?.error ||
        data?.detail ||
        data?.message ||
        `Bridge HTTP ${response.status}`;
      return {
        ok: false,
        status: response.status,
        port,
        hasToken: Boolean(token),
        needsToken: response.status === 401 || response.status === 403 || !token,
        error: errMsg,
        data,
      };
    }

    return {
      ok: true,
      status: response.status,
      port,
      hasToken: Boolean(token),
      data: data ?? {},
    };
  } catch (err) {
    const isTimeout = err && err.name === "AbortError";
    return {
      ok: false,
      status: 0,
      port,
      hasToken: Boolean(token),
      needsToken: !token,
      offline: true,
      error: isTimeout
        ? `连接本机 Octopus Bridge (127.0.0.1:${port}) 超时`
        : `无法连接本机 Octopus Bridge (127.0.0.1:${port})，请确认 Antigravity Octopus MCP 服务已启动`,
    };
  } finally {
    clearTimeout(timer);
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message.type !== "string") {
    return false;
  }

  (async () => {
    switch (message.type) {
      case "OCTOPUS_GET_CONFIG": {
        const cfg = await getBridgeConfig();
        const isTrustedExtensionPage = !sender?.tab;
        return {
          ok: true,
          port: cfg.port,
          hasToken: Boolean(cfg.token),
          ...(isTrustedExtensionPage ? { token: cfg.token } : {}),
        };
      }

      case "OCTOPUS_SAVE_CONFIG": {
        const saved = await saveBridgeConfig({
          port: message.port,
          token: message.token,
          clearToken: Boolean(message.clearToken),
        });
        return {
          ok: true,
          ...saved,
        };
      }

      case "OCTOPUS_GET_STATUS": {
        return await callLocalBridge("/api/v1/status", { method: "GET" });
      }

      case "OCTOPUS_ENROLL_NODE": {
        if (!message.payload || typeof message.payload !== "object") {
          return { ok: false, error: "缺少节点注册参数 payload" };
        }
        return await callLocalBridge("/api/v1/nodes/enroll", {
          method: "POST",
          body: message.payload,
        });
      }

      case "OCTOPUS_STOP_BILLING": {
        const nodeId = String(message.node_id || "").trim();
        if (!nodeId) {
          return { ok: false, error: "缺少 node_id" };
        }
        const body = { node_id: nodeId };
        if (message.session_id) {
          body.session_id = String(message.session_id);
        }
        return await callLocalBridge("/api/v1/nodes/stop-billing", {
          method: "POST",
          body,
        });
      }

      default:
        return { ok: false, error: `未知消息类型: ${message.type}` };
    }
  })()
    .then((res) => sendResponse(res))
    .catch((err) =>
      sendResponse({
        ok: false,
        error: err instanceof Error ? err.message : String(err),
      })
    );

  return true;
});
