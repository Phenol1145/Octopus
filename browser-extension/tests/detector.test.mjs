import test from "node:test";
import assert from "node:assert/strict";

import {
  parseSshCommand,
  extractPrice,
  extractGpuInfo,
  extractInstances,
  buildEnrollPayload,
  normalizeBridgeStatus,
  matchProviderFromProfiles,
  applyProviderProfile,
  resolveProviderProfiles,
  groupNodesByProvider,
} from "../src/detector.mjs";

test("extracts AutoDL SSH command, provider, workdir, slug, CNY price, and GPU info", () => {
  const rowText = `
    实例ID: autodl-container-9f8e7d6c
    RTX 4090 * 1 | 24GB 显存
    登录指令: ssh -p 38122 root@connect.westb.seetacloud.com 复制
    计费: ￥2.48/时 (余额 ￥96.00)
  `;

  const instances = extractInstances(rowText, {
    pageUrl: "https://www.autodl.com/console/instance/list",
  });

  assert.equal(instances.length, 1);
  const inst = instances[0];
  assert.equal(inst.sshCommand, "ssh -p 38122 root@connect.westb.seetacloud.com");
  assert.equal(inst.provider, "autodl");
  assert.equal(inst.user, "root");
  assert.equal(inst.host, "connect.westb.seetacloud.com");
  assert.equal(inst.port, 38122);
  assert.equal(inst.workdir, "/root/autodl-tmp");
  assert.equal(inst.nodeId, "autodl-westb-38122");
  assert.equal(inst.hourlyRate, 2.48);
  assert.equal(inst.currency, "CNY");
  assert.equal(inst.gpuModel, "RTX 4090");
  assert.equal(inst.gpuCount, 1);
});

test("extractPrice parses CNY and USD hourly rates and ignores non-hourly wallet balances", () => {
  assert.deepEqual(extractPrice("￥2.48/时"), { rate: 2.48, currency: "CNY" });
  assert.deepEqual(extractPrice("¥ 1.98 / 小时"), { rate: 1.98, currency: "CNY" });
  assert.deepEqual(extractPrice("特惠 3.60元/小时"), { rate: 3.6, currency: "CNY" });
  assert.deepEqual(extractPrice("$2.89/hr"), { rate: 2.89, currency: "USD" });
  assert.deepEqual(extractPrice("$ 0.74 / hour"), { rate: 0.74, currency: "USD" });
  assert.equal(extractPrice("账户余额: ￥128.50"), null);
});

test("extractGpuInfo parses both 'Model * Count' and 'Count * Model' patterns", () => {
  assert.deepEqual(extractGpuInfo("RTX 4090 * 1"), {
    gpuModel: "RTX 4090",
    gpuCount: 1,
  });
  assert.deepEqual(extractGpuInfo("2 * A800-80GB"), {
    gpuModel: "A800-80GB",
    gpuCount: 2,
  });
  assert.deepEqual(extractGpuInfo("4 x H100 80GB SXM"), {
    gpuModel: "H100 80GB",
    gpuCount: 4,
  });
});

test("extracts RunPod direct TCP SSH and proxy SSH commands with /workspace and USD rate", () => {
  const directBlock = `
    RunPod Pod: My-H100-Pod
    1 x H100 PCIe | $2.89/hr
    SSH over exposed TCP:
    ssh root@194.26.196.12 -p 22104 -i ~/.ssh/id_ed25519
  `;
  const direct = extractInstances(directBlock, {
    pageUrl: "https://www.runpod.io/console/pods",
  });
  assert.equal(direct.length, 1);
  assert.equal(
    direct[0].sshCommand,
    "ssh root@194.26.196.12 -p 22104 -i ~/.ssh/id_ed25519"
  );
  assert.equal(direct[0].provider, "runpod");
  assert.equal(direct[0].workdir, "/workspace");
  assert.equal(direct[0].host, "194.26.196.12");
  assert.equal(direct[0].port, 22104);
  assert.equal(direct[0].identityFile, "~/.ssh/id_ed25519");
  assert.equal(direct[0].hourlyRate, 2.89);
  assert.equal(direct[0].currency, "USD");

  const proxy = extractInstances("Connect: ssh pod123@ssh.runpod.io ($1.99/hr)");
  assert.equal(proxy.length, 1);
  assert.equal(proxy[0].sshCommand, "ssh pod123@ssh.runpod.io");
  assert.equal(proxy[0].provider, "runpod");
  assert.equal(proxy[0].user, "pod123");
  assert.equal(proxy[0].host, "ssh.runpod.io");
  assert.equal(proxy[0].port, 22);
  assert.equal(proxy[0].workdir, "/workspace");
  assert.equal(proxy[0].nodeId, "runpod-pod123");
  assert.equal(proxy[0].hourlyRate, 1.99);
  assert.equal(proxy[0].currency, "USD");
});

test("extracts Vast.ai SSH command with local port forwarding, /workspace, and USD price", () => {
  const vastText = `
    Instance #12944012 | 2 * RTX 4090 | $0.78/hr
    ssh -p 41022 root@ssh5.vast.ai -L 8080:localhost:8080
  `;
  const list = extractInstances(vastText, {
    pageUrl: "https://cloud.vast.ai/instances/",
  });

  assert.equal(list.length, 1);
  assert.equal(
    list[0].sshCommand,
    "ssh -p 41022 root@ssh5.vast.ai -L 8080:localhost:8080"
  );
  assert.equal(list[0].provider, "vastai");
  assert.equal(list[0].workdir, "/workspace");
  assert.equal(list[0].port, 41022);
  assert.equal(list[0].host, "ssh5.vast.ai");
  assert.equal(list[0].nodeId, "vastai-ssh5-41022");
  assert.equal(list[0].hourlyRate, 0.78);
  assert.equal(list[0].currency, "USD");
  assert.equal(list[0].gpuModel, "RTX 4090");
  assert.equal(list[0].gpuCount, 2);
});

test("extracts Featurize, Matpool, Lambda, and generic OpenSSH ProxyJump commands", () => {
  const featurize = extractInstances(
    "ssh -p 31022 featurize@workspace.featurize.cn | ¥ 1.98 / 小时 | RTX 3090 * 1",
    { pageUrl: "https://featurize.cn/ console" }
  );
  assert.equal(featurize.length, 1);
  assert.equal(featurize[0].provider, "featurize");
  assert.equal(featurize[0].hourlyRate, 1.98);
  assert.equal(featurize[0].currency, "CNY");

  const matpool = extractInstances("ssh -p 20412 root@hz-2.matpool.com", {
    pageUrl: "https://matpool.com/console",
  });
  assert.equal(matpool.length, 1);
  assert.equal(matpool[0].provider, "matpool");

  const lambda = extractInstances(
    "ssh -i ~/.ssh/lambda.pem ubuntu@150.136.112.45 ($1.29/hr)",
    { pageUrl: "https://cloud.lambdalabs.com/instances" }
  );
  assert.equal(lambda.length, 1);
  assert.equal(lambda[0].provider, "lambda");
  assert.equal(lambda[0].user, "ubuntu");
  assert.equal(lambda[0].identityFile, "~/.ssh/lambda.pem");

  const jump = parseSshCommand("ssh -J jump@1.2.3.4 ubuntu@10.0.0.8 -p 2222");
  assert.ok(jump);
  assert.equal(jump.proxyJump, "jump@1.2.3.4");
  assert.equal(jump.user, "ubuntu");
  assert.equal(jump.host, "10.0.0.8");
  assert.equal(jump.port, 2222);

  const jumpInstances = extractInstances(
    "Lab node: ssh -J jump@1.2.3.4 ubuntu@10.0.0.8 -p 2222 (2 * A800-80GB)"
  );
  assert.equal(jumpInstances.length, 1);
  assert.equal(jumpInstances[0].provider, "custom");
  assert.equal(jumpInstances[0].proxyJump, "jump@1.2.3.4");
  assert.equal(jumpInstances[0].gpuModel, "A800-80GB");
  assert.equal(jumpInstances[0].gpuCount, 2);
});

test("deduplicates identical SSH targets on a page and ignores prose mentions of ssh", () => {
  const pageText = `
    Please use ssh to connect to your instance once booted.
    Card summary: ssh -p 38122 root@connect.westb.seetacloud.com
    Modal detail: 2 * A800-80GB | ￥9.80/时 | ssh -p 38122 root@connect.westb.seetacloud.com 复制
    Lab cluster: ssh -J jump@1.2.3.4 ubuntu@10.0.0.8 -p 2222
    Duplicate lab: ssh -J jump@1.2.3.4 ubuntu@10.0.0.8 -p 2222
  `;

  const results = extractInstances(pageText, {
    pageUrl: "https://www.autodl.com/console/instance/list",
  });

  assert.equal(results.length, 2);
  assert.equal(results[0].nodeId, "autodl-westb-38122");
  assert.equal(results[0].gpuModel, "A800-80GB");
  assert.equal(results[0].gpuCount, 2);
  assert.equal(results[0].hourlyRate, 9.8);
  assert.equal(results[1].host, "10.0.0.8");
  assert.equal(results[1].port, 2222);
});

test("buildEnrollPayload validates edited SSH command and formats numeric and boolean fields", () => {
  const payload = buildEnrollPayload({
    node_id: " autodl-westb-38122 ",
    ssh_command: "ssh -p 38122 root@connect.westb.seetacloud.com",
    password: "s3cr3t-password",
    workdir: "/root/autodl-tmp",
    hourly_rate: "2.48",
    currency: "CNY",
    billing_mode: "per_instance",
    budget_limit: "50",
    auto_shutdown_on_idle: true,
    start_billing: true,
    project: "llm-pretrain",
    gpu_model: "RTX 4090",
    gpu_count: "1",
  });

  assert.equal(payload.node_id, "autodl-westb-38122");
  assert.equal(payload.host, "connect.westb.seetacloud.com");
  assert.equal(payload.port, 38122);
  assert.equal(payload.user, "root");
  assert.equal(payload.provider, "autodl");
  assert.equal(payload.password, "s3cr3t-password");
  assert.equal(payload.hourly_rate, 2.48);
  assert.equal(payload.budget_limit, 50);
  assert.equal(payload.auto_shutdown_on_idle, true);
  assert.equal(payload.start_billing, true);
  assert.equal(payload.project, "llm-pretrain");
});

test("normalizeBridgeStatus handles array or map nodes and computes active fleet burn summary", () => {
  const normalized = normalizeBridgeStatus({
    ok: true,
    nodes: [
      {
        node_id: "autodl-westb-38122",
        host: "connect.westb.seetacloud.com",
        port: 38122,
        provider: "autodl",
        cost_policy: { hourly_rate: 2.48, currency: "CNY", billing_mode: "per_instance" },
      },
      {
        node_id: "runpod-h100",
        host: "194.26.196.12",
        port: 22104,
        provider: "runpod",
        cost_policy: { hourly_rate: 2.89, currency: "USD", billing_mode: "per_gpu" },
      },
    ],
    active_sessions: [
      {
        session_id: "sess-1",
        node_id: "autodl-westb-38122",
        state: "active",
        hourly_rate: 2.48,
        currency: "CNY",
        billing_mode: "per_instance",
        gpu_count: 1,
      },
      {
        session_id: "sess-2",
        node_id: "runpod-h100",
        state: "active",
        hourly_rate: 2.89,
        currency: "USD",
        billing_mode: "per_gpu",
        gpu_count: 2,
      },
    ],
  });

  assert.equal(normalized.nodes.length, 2);
  assert.equal(normalized.activeNodeIds.has("autodl-westb-38122"), true);
  assert.equal(normalized.activeNodeIds.has("runpod-h100"), true);
  assert.match(normalized.burnSummary, /¥2\.48\/h/);
  assert.match(normalized.burnSummary, /\$5\.78\/h/);
});

test("matchProviderFromProfiles matches custom ProviderProfiles with wildcard host_patterns before built-in fallbacks", () => {
  const aliyunPaiProfile = {
    provider_id: "aliyun-pai",
    display_name: "阿里云 PAI",
    host_patterns: ["*.pai.aliyuncs.com", "10.88.*"],
    default_workdir: "/mnt/workspace",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 15.0,
    default_auto_shutdown_on_idle: true,
  };
  const customWestAutodl = {
    provider_id: "team-westb",
    display_name: "Team WestB Dedicated",
    host_patterns: ["connect.westb.seetacloud.com"],
    default_workdir: "/root/autodl-tmp/team",
    default_currency: "CNY",
    default_billing_mode: "per_gpu",
    default_hourly_rate: 6.5,
    default_auto_shutdown_on_idle: true,
  };
  const builtinCustom = {
    provider_id: "custom",
    display_name: "Custom SSH",
    host_patterns: [],
    default_workdir: "~/workspace",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    builtin: true,
  };
  const builtinAutodl = {
    provider_id: "autodl",
    display_name: "AutoDL",
    host_patterns: ["*.seetacloud.com", "*.autodl.com"],
    default_workdir: "/root/autodl-tmp",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    builtin: true,
  };

  // Even when built-in profiles appear earlier in providers array, custom profiles match FIRST
  const providers = [builtinAutodl, builtinCustom, aliyunPaiProfile, customWestAutodl];

  const paiFqdn = parseSshCommand("ssh -p 2222 root@dsw-09.cn-shanghai.pai.aliyuncs.com");
  const matchedFqdn = matchProviderFromProfiles(paiFqdn, {
    pageUrl: "https://pai.console.aliyun.com/",
    contextText: "",
    providers,
  });
  assert.equal(matchedFqdn.provider_id, "aliyun-pai");
  assert.equal(matchedFqdn.display_name, "阿里云 PAI");

  // Private IP matching 10.88.* matches aliyun-pai BEFORE built-in RFC1918 -> "custom" fallback
  const paiVpc = parseSshCommand("ssh root@10.88.16.42 -p 22");
  const matchedVpc = matchProviderFromProfiles(paiVpc, {
    pageUrl: "",
    contextText: "",
    providers,
  });
  assert.equal(matchedVpc.provider_id, "aliyun-pai");

  // Non-matching private IP still falls back to built-in "custom"
  const otherPrivate = parseSshCommand("ssh ubuntu@10.0.0.8 -p 2222");
  const matchedPrivate = matchProviderFromProfiles(otherPrivate, {
    providers,
  });
  assert.equal(matchedPrivate.provider_id, "custom");

  // Custom override on specific seetacloud host wins over built-in *.seetacloud.com
  const westb = parseSshCommand("ssh -p 38122 root@connect.westb.seetacloud.com");
  const matchedWestb = matchProviderFromProfiles(westb, { providers });
  assert.equal(matchedWestb.provider_id, "team-westb");

  // Non-overridden seetacloud host still matches built-in autodl
  const east = parseSshCommand("ssh -p 38122 root@connect.east.seetacloud.com");
  const matchedEast = matchProviderFromProfiles(east, { providers });
  assert.equal(matchedEast.provider_id, "autodl");
});

test("applyProviderProfile populates template defaults and fills default_hourly_rate only when no page price was scraped", () => {
  const aliyunPaiProfile = {
    provider_id: "aliyun-pai",
    display_name: "阿里云 PAI",
    host_patterns: ["*.pai.aliyuncs.com", "10.88.*"],
    default_workdir: "/mnt/workspace",
    default_currency: "CNY",
    default_billing_mode: "per_gpu",
    default_hourly_rate: 15.0,
    default_auto_shutdown_on_idle: true,
    default_role: "worker",
  };

  // 1. No webpage price -> fills hourlyRate from profile.default_hourly_rate
  const unpricedCandidate = {
    nodeId: "pai-dsw-01",
    sshCommand: "ssh root@dsw-01.pai.aliyuncs.com",
    user: "root",
    host: "dsw-01.pai.aliyuncs.com",
    port: 22,
    hourlyRate: 0,
  };
  const filled = applyProviderProfile(unpricedCandidate, aliyunPaiProfile);
  assert.equal(filled.provider, "aliyun-pai");
  assert.equal(filled.workdir, "/mnt/workspace");
  assert.equal(filled.currency, "CNY");
  assert.equal(filled.billing_mode, "per_gpu");
  assert.equal(filled.auto_shutdown_on_idle, true);
  assert.equal(filled.role, "worker");
  assert.equal(filled.hourlyRate, 15.0);

  // 2. Webpage exposed an explicit scraped price -> preserves scraped hourlyRate!
  const pricedCandidate = {
    nodeId: "pai-dsw-02",
    sshCommand: "ssh root@dsw-02.pai.aliyuncs.com",
    user: "root",
    host: "dsw-02.pai.aliyuncs.com",
    port: 22,
    hourlyRate: 21.8,
    currency: "CNY",
  };
  const preserved = applyProviderProfile(pricedCandidate, aliyunPaiProfile);
  assert.equal(preserved.provider, "aliyun-pai");
  assert.equal(preserved.workdir, "/mnt/workspace");
  assert.equal(preserved.currency, "CNY");
  assert.equal(preserved.billing_mode, "per_gpu");
  assert.equal(preserved.auto_shutdown_on_idle, true);
  assert.equal(preserved.role, "worker");
  assert.equal(preserved.hourlyRate, 21.8);

  // 3. Slurm profile populates role = slurm_login
  const slurmProfile = {
    provider_id: "slurm",
    display_name: "Slurm Cluster",
    host_patterns: ["*.hpc.edu.cn"],
    default_workdir: "/scratch/work",
    default_currency: "CNY",
    default_billing_mode: "per_instance",
    default_hourly_rate: 0,
    default_auto_shutdown_on_idle: false,
    default_role: "slurm_login",
  };
  const slurmApplied = applyProviderProfile({ host: "login01.hpc.edu.cn" }, slurmProfile);
  assert.equal(slurmApplied.provider, "slurm");
  assert.equal(slurmApplied.role, "slurm_login");
  assert.equal(slurmApplied.workdir, "/scratch/work");

  // 4. extractInstances integrates custom providers end-to-end (unpriced vs priced)
  const extracted = extractInstances(
    [
      "DSW Node A (A100 * 1): ssh root@dsw-a.pai.aliyuncs.com",
      "DSW Node B (H800 * 1 | ￥28.50/时): ssh root@dsw-b.pai.aliyuncs.com",
    ].join("\n"),
    { providers: [aliyunPaiProfile] }
  );
  assert.equal(extracted.length, 2);
  assert.equal(extracted[0].provider, "aliyun-pai");
  assert.equal(extracted[0].workdir, "/mnt/workspace");
  assert.equal(extracted[0].hourlyRate, 15.0);
  assert.equal(extracted[0].auto_shutdown_on_idle, true);
  assert.equal(extracted[1].provider, "aliyun-pai");
  assert.equal(extracted[1].hourlyRate, 28.5);
});

test("normalizeBridgeStatus extracts providers array alongside nodes, activeNodeIds, and burnSummary", () => {
  const statusPayload = {
    ok: true,
    nodes: [
      {
        node_id: "pai-a100-1",
        host: "dsw-01.pai.aliyuncs.com",
        port: 22,
        provider: "aliyun-pai",
        billing_active: true,
        cost_policy: { hourly_rate: 15.0, currency: "CNY", billing_mode: "per_instance" },
      },
    ],
    providers: [
      {
        provider_id: "autodl",
        display_name: "AutoDL",
        host_patterns: ["*.seetacloud.com", "*.autodl.com"],
        default_workdir: "/root/autodl-tmp",
        default_currency: "CNY",
        default_billing_mode: "per_instance",
        default_hourly_rate: 0,
        default_auto_shutdown_on_idle: false,
      },
      {
        provider_id: "aliyun-pai",
        display_name: "阿里云 PAI",
        host_patterns: ["*.pai.aliyuncs.com", "10.88.*"],
        default_workdir: "/mnt/workspace",
        default_currency: "CNY",
        default_billing_mode: "per_instance",
        default_hourly_rate: 15.0,
        default_auto_shutdown_on_idle: true,
      },
    ],
  };

  const normalized = normalizeBridgeStatus(statusPayload);
  assert.ok(Array.isArray(normalized.providers));
  assert.equal(normalized.providers.length, 2);
  assert.equal(normalized.providers[1].provider_id, "aliyun-pai");
  assert.equal(normalized.providers[1].display_name, "阿里云 PAI");
  assert.deepEqual(normalized.providers[1].host_patterns, ["*.pai.aliyuncs.com", "10.88.*"]);
  assert.equal(normalized.providers[1].default_hourly_rate, 15.0);
  assert.equal(normalized.nodes.length, 1);
  assert.equal(normalized.activeNodeIds.has("pai-a100-1"), true);
  assert.match(normalized.burnSummary, /¥15\.00\/h/);

  // Fallback presets & node grouping helpers
  const catalog = resolveProviderProfiles([]);
  const builtinIds = catalog.map((p) => p.provider_id);
  for (const expectedId of [
    "autodl",
    "runpod",
    "vastai",
    "featurize",
    "matpool",
    "lambda",
    "slurm",
    "custom",
  ]) {
    assert.ok(builtinIds.includes(expectedId), `missing built-in preset ${expectedId}`);
  }

  const groups = groupNodesByProvider(
    [
      { node_id: "pai-1", provider: "aliyun-pai" },
      { node_id: "autodl-1", provider: "autodl" },
      { node_id: "pai-2", provider: "aliyun-pai" },
    ],
    normalized.providers
  );
  assert.equal(groups.length, 2);
  assert.equal(groups[0].provider_id, "aliyun-pai");
  assert.equal(groups[0].display_name, "阿里云 PAI");
  assert.equal(groups[0].nodes.length, 2);
  assert.equal(groups[1].provider_id, "autodl");
  assert.equal(groups[1].nodes.length, 1);

  // buildEnrollPayload respects custom provider defaults and role
  const paiEnrollPayload = buildEnrollPayload(
    {
      ssh_command: "ssh root@10.88.20.5 -p 22",
      provider: "aliyun-pai",
      auto_shutdown_on_idle: true,
      start_billing: true,
    },
    { providers: normalized.providers }
  );
  assert.equal(paiEnrollPayload.provider, "aliyun-pai");
  assert.equal(paiEnrollPayload.workdir, "/mnt/workspace");
  assert.equal(paiEnrollPayload.hourly_rate, 15.0);
  assert.equal(paiEnrollPayload.currency, "CNY");
  assert.equal(paiEnrollPayload.role, "direct");
});

test("buildEnrollPayload defaults visibility to 'public' and omits empty workspace_id", () => {
  const payload = buildEnrollPayload({
    ssh_command: "ssh -p 38122 root@connect.westb.seetacloud.com",
    workspace_id: "   ",
  });

  assert.equal(payload.visibility, "public");
  assert.equal("workspace_id" in payload, false);
});

test("buildEnrollPayload normalizes 'private' visibility and trims workspace_id", () => {
  const privatePayload = buildEnrollPayload({
    ssh_command: "ssh root@194.26.196.12 -p 22104 -i ~/.ssh/id_ed25519",
    provider: "runpod",
    visibility: " PRIVATE ",
    workspace_id: "  exp-v1-isolated  ",
  });

  assert.equal(privatePayload.visibility, "private");
  assert.equal(privatePayload.workspace_id, "exp-v1-isolated");

  const fallbackPublicPayload = buildEnrollPayload({
    ssh_command: "ssh -p 41022 root@ssh5.vast.ai",
    visibility: "unknown-mode",
    workspace_id: "shared-team-pool",
  });

  assert.equal(fallbackPublicPayload.visibility, "public");
  assert.equal(fallbackPublicPayload.workspace_id, "shared-team-pool");
});

