/* Lucky × natfrp mapping manager - front-end controller */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    mappings: [],
    settings: null,
    variables: [],
    logs: [],
    listeners: [],
    nodes: [],
    ddnsTasks: [],
    groups: null,
    activeTab: "mappings",
    domainStatus: {},
    statusSummary: null,
    statusCheckedAt: "",
    statusLoading: false,
    statusLoaded: false,
    statusError: "",
  };
  let statusRequestSeq = 0;
  let statusRefreshTimer = null;

  // ------------------------------------------------------------------ templates
  function isTemplateText(value) {
    return /\{\{|\}\}/.test(String(value ?? ""));
  }

  function rawTemplate(source, key) {
    const templates = source && source.templates;
    if (!templates || typeof templates !== "object") return undefined;
    const value = templates[key];
    if (value === undefined || value === null) return undefined;
    return String(value);
  }

  function templateValue(source, key, fallback = "") {
    const raw = rawTemplate(source, key);
    if (raw !== undefined) return raw;
    const value = source ? source[key] : undefined;
    if (value === undefined || value === null || value === "") return fallback;
    return String(value);
  }

  // ------------------------------------------------------------------ helpers
  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => {
      switch (ch) {
        case "&":
          return "&amp;";
        case "<":
          return "&lt;";
        case ">":
          return "&gt;";
        case '"':
          return "&quot;";
        default:
          return "&#39;";
      }
    });
  }

  function formatTime(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    try {
      return new Intl.DateTimeFormat("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).format(date);
    } catch {
      return date.toLocaleString();
    }
  }

  function setBusy(button, busy, label) {
    if (!button) return;
    if (busy) {
      if (!button.dataset.originalHtml) {
        button.dataset.originalHtml = button.innerHTML;
      }
      button.disabled = true;
      button.textContent = label || "处理中…";
    } else {
      button.disabled = false;
      if (button.dataset.originalHtml) {
        button.innerHTML = button.dataset.originalHtml;
        delete button.dataset.originalHtml;
      }
    }
  }

  function toast(message, type = "info", timeout) {
    if (!message) return;
    const stack = $("toastStack");
    const item = document.createElement("div");
    item.className = `toast ${type}`;
    const icon = document.createElement("span");
    icon.className = "toast-icon";
    const text = document.createElement("div");
    text.textContent = message;
    item.append(icon, text);
    while (stack.children.length >= 4) {
      stack.firstElementChild?.remove();
    }
    stack.appendChild(item);
    const duration = timeout || (type === "error" ? 7000 : type === "warning" ? 5500 : 3800);
    window.setTimeout(() => {
      item.classList.add("leaving");
      window.setTimeout(() => item.remove(), 220);
    }, duration);
  }

  async function api(path, options = {}) {
    const opts = { ...options, headers: { Accept: "application/json", ...(options.headers || {}) } };
    if (opts.body !== undefined && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    let response;
    try {
      response = await fetch(path, opts);
    } catch (error) {
      throw new Error(`无法连接本地服务：${error.message}`);
    }
    let data = null;
    const text = await response.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = null;
      }
    }
    if (!response.ok) {
      const error = new Error(
        (data && (data.error || data.message)) || `请求失败（HTTP ${response.status}）`
      );
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  function showInline(elementId, ok, message) {
    const element = $(elementId);
    if (!element) return;
    element.hidden = false;
    element.textContent = message;
    element.classList.toggle("ok", Boolean(ok));
    element.classList.toggle("fail", !ok);
  }

  function handleSyncOutcome(sync, label) {
    if (!sync) {
      toast(`${label}（未执行同步）`, "info");
      return;
    }
    const detail = sync.message || "";
    if (sync.status === "success") {
      toast(detail ? `${label}：${detail}` : `${label}成功`, "success", 4500);
    } else if (sync.status === "partial") {
      toast(`${label}，部分同步失败：${detail}`, "warning", 8000);
    } else {
      toast(`${label}，同步失败：${detail}`, "error", 9000);
    }
  }

  function notifyPool(data) {
    if (!data) return;
    if (data.natfrp?.message) {
      toast(`natfrp 分组：${data.natfrp.message}`, data.natfrp.ok === false ? "error" : "info", 9000);
    }
    if (data.ddns?.message) {
      toast(`Lucky DDNS：${data.ddns.message}`, data.ddns.ok === false ? "error" : "info", 9000);
    }
    if (data.service?.message) {
      toast(`启动器：${data.service.message}`, data.service.ok === false ? "error" : "info", 9000);
    }
  }

  function observedGroups() {
    return state.groups?.observed || [];
  }

  function currentGroups() {
    const observed = observedGroups();
    return observed.length ? observed : (state.groups?.items || []);
  }

  function findGroupForDomain(domain) {
    const needle = String(domain || "").toLowerCase();
    return currentGroups().find((group) =>
      (group.domains || []).some((item) => String(item).toLowerCase() === needle)
    ) || null;
  }

  function mappingNameForDomain(domain) {
    const needle = String(domain || "").toLowerCase();
    const mapping = state.mappings.find((item) =>
      (item.domains || []).some((value) => String(value).toLowerCase() === needle)
    );
    return mapping ? mapping.name : "—";
  }

  // ------------------------------------------------------- domain connectivity
  const CONNECTIVITY_LABELS = {
    online: "在线",
    unhealthy: "服务异常",
    offline: "无法访问",
    disabled: "已停用",
    checking: "检测中",
    unknown: "未检测",
  };

  function connectivityEntry(domain) {
    return state.domainStatus[String(domain || "").toLowerCase()] || null;
  }

  function connectivityStateFor(domain) {
    const entry = connectivityEntry(domain);
    if (entry) return entry.state || "unknown";
    if (state.statusLoading) return "checking";
    return "unknown";
  }

  function connectivityLabel(value) {
    return CONNECTIVITY_LABELS[value] || "未检测";
  }

  function connectivityTooltip(domain) {
    const entry = connectivityEntry(domain);
    if (!entry) {
      if (state.statusError) return `外网状态检测失败：${state.statusError}`;
      return state.statusLoading ? "外网状态检测中…" : "外网状态尚未检测";
    }
    const stateName = entry.state || "unknown";
    const parts = [`外网${connectivityLabel(stateName)}`];
    if (entry.http_status) parts.push(`HTTP ${entry.http_status}`);
    if (entry.latency_ms !== null && entry.latency_ms !== undefined) {
      parts.push(`${entry.latency_ms} ms`);
    }
    if (entry.error) parts.push(entry.error);
    return parts.join(" · ");
  }

  function connectivityDot(domain) {
    const stateName = connectivityStateFor(domain);
    return `<span class="connectivity-dot ${escapeHtml(stateName)}" aria-hidden="true"></span>`;
  }

  function connectivityPill(domain) {
    const stateName = connectivityStateFor(domain);
    return `<span class="status-pill ext ${escapeHtml(stateName)}" title="${escapeHtml(connectivityTooltip(domain))}">${escapeHtml(connectivityLabel(stateName))}</span>`;
  }

  function mappingConnectivitySummary(mapping) {
    if (!mapping.enabled) return { label: "映射已停用", state: "disabled" };
    const domains = mapping.domains || [];
    if (!domains.length) return { label: "没有外部域名", state: "unknown" };
    const entries = domains.map((domain) => connectivityEntry(domain)).filter(Boolean);
    if (entries.length < domains.length) {
      if (state.statusError) return { label: "外网状态检测失败", state: "offline" };
      if (state.statusLoading) return { label: "正在检测外部域名…", state: "checking" };
      return { label: state.statusLoaded ? "部分域名未检测" : "等待外网检测", state: "unknown" };
    }
    const counts = { online: 0, unhealthy: 0, offline: 0, disabled: 0 };
    for (const entry of entries) {
      const stateName = entry.state || "unknown";
      if (stateName in counts) counts[stateName] += 1;
    }
    const pieces = [];
    if (counts.online) pieces.push(`${counts.online} 个在线`);
    if (counts.unhealthy) pieces.push(`${counts.unhealthy} 个服务异常`);
    if (counts.offline) pieces.push(`${counts.offline} 个无法访问`);
    if (counts.disabled) pieces.push(`${counts.disabled} 个已停用`);
    const label = pieces.join(" · ") || "等待外网检测";
    const stateName = counts.offline
      ? "offline"
      : counts.unhealthy
        ? "unhealthy"
        : counts.online
          ? "online"
          : counts.disabled
            ? "disabled"
            : "unknown";
    return { label, state: stateName };
  }

  function renderDomainStatusSummary() {
    const text = $("statusSummaryText");
    const dot = $("statusSummaryDot");
    const button = $("statusRefreshBtn");
    if (!text || !dot || !button) return;
    const summary = state.statusSummary;
    let stateName = "unknown";
    let label = "外网状态：等待检测";
    if (state.statusLoading) {
      stateName = "checking";
      label = "外网状态检测中…";
    } else if (state.statusError) {
      stateName = "offline";
      label = "外网状态检测失败";
    } else if (summary) {
      const enabledTotal =
        (summary.online || 0) + (summary.unhealthy || 0) + (summary.offline || 0);
      if (!summary.total) {
        label = "外网状态：暂无域名";
      } else if (!enabledTotal) {
        label = `外网状态：${summary.disabled || 0} 个域名已停用`;
        stateName = "disabled";
      } else {
        const problems = [];
        if (summary.unhealthy) problems.push(`${summary.unhealthy} 个服务异常`);
        if (summary.offline) problems.push(`${summary.offline} 个无法访问`);
        label = `外网在线 ${summary.online || 0}/${enabledTotal}${problems.length ? ` · ${problems.join(" · ")}` : ""}`;
        stateName = summary.offline
          ? "offline"
          : summary.unhealthy
            ? "unhealthy"
            : "online";
      }
    }
    dot.className = `summary-dot ${stateName}`;
    text.textContent = label;
    const details = [];
    if (summary?.disabled) details.push(`${summary.disabled} 个域名已停用`);
    if (state.statusError) details.push(`错误：${state.statusError}`);
    if (state.statusCheckedAt) details.push(`检测于 ${formatTime(state.statusCheckedAt)}`);
    button.title = `点击重新检测外部域名是否联通${details.length ? `（${details.join("；")}）` : ""}`;
  }

  function scheduleDomainStatusRefresh() {
    window.clearTimeout(statusRefreshTimer);
    statusRefreshTimer = window.setTimeout(() => {
      loadDomainStatuses({ silent: true });
    }, 300);
  }

  // ----------------------------------------------------------------- variables
  function renderVariables() {
    const container = $("variableRows");
    if (!container) return;
    if (!state.variables.length) {
      container.innerHTML =
        '<div class="variable-empty">还没有全局变量。点击「+ 添加变量」创建，在需要的位置用 {{变量名}} 引用。</div>';
    } else {
      container.innerHTML = state.variables
        .map(
          (item, index) => `
          <div class="variable-row" data-index="${index}">
            <input type="text" class="variable-name" value="${escapeHtml(item.name)}" placeholder="变量名，例如 nas_host" aria-label="变量名" autocomplete="off" spellcheck="false">
            <input type="text" class="variable-value" value="${escapeHtml(item.value)}" placeholder="变量值，例如 192.168.4.48" aria-label="变量值" autocomplete="off" spellcheck="false">
            <button class="btn ghost small variable-remove" type="button" data-action="remove-variable" title="删除该变量">删除</button>
          </div>`
        )
        .join("");
    }
    const badge = $("variablesState");
    if (badge) {
      const count = state.variables.length;
      badge.textContent = count ? `${count} 个变量` : "未配置";
      badge.classList.toggle("configured", count > 0);
    }
  }

  async function loadVariables(showError = false) {
    try {
      const data = await api("/api/variables");
      state.variables = (data.items || []).map((item) => ({
        name: String(item.name ?? ""),
        value: String(item.value ?? ""),
      }));
    } catch (error) {
      if (showError) toast(error.message, "error");
    }
    renderVariables();
  }

  async function saveVariables() {
    const payload = {
      items: state.variables.map((item) => ({ name: item.name, value: item.value })),
    };
    const data = await api("/api/variables", { method: "PUT", body: payload });
    state.variables = (data.items || []).map((item) => ({
      name: String(item.name ?? ""),
      value: String(item.value ?? ""),
    }));
    if (data.settings) state.settings = data.settings;
    renderVariables();
    renderSettings();
    const updated = Number(data.updated_mapping_count || 0);
    showInline(
      "variablesResult",
      true,
      `全局变量已保存，已重新解析 ${updated} 个映射；不会自动同步到 Lucky / natfrp，请按需在映射页同步。`
    );
    toast("全局变量已保存", "success");
    await Promise.all([
      loadMappings({ silent: true }),
      loadLogs({ silent: true }),
      loadListeners(false),
      loadDdnsTasks(false),
      loadNodes(false),
    ]);
    await loadGroups(false);
    scheduleDomainStatusRefresh();
  }

  function populateTunnelType() {
    const select = $("natfrpTunnelType");
    if (!select) return;
    select.querySelectorAll("option[data-template-option='true']").forEach((option) => option.remove());
    const raw = rawTemplate(state.settings, "natfrp_tunnel_type");
    const value = raw !== undefined
      ? raw
      : (state.settings?.natfrp_tunnel_type === "http" ? "http" : "https");
    if (value && value !== "http" && value !== "https") {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = `${value}（模板）`;
      option.dataset.templateOption = "true";
      select.insertBefore(option, select.firstChild);
    }
    select.value = value || "https";
  }

  // ------------------------------------------------------------------ settings
  function renderSettings() {
    const s = state.settings;
    if (!s) return;
    $("luckyBaseUrl").value = templateValue(s, "lucky_base_url", "http://127.0.0.1:16601");
    $("luckyAccount").value = templateValue(s, "lucky_account", "");
    $("luckyPassword").value = "";
    $("luckyPassword").placeholder = s.lucky_password_set
      ? `已保存（${s.lucky_password_hint}），留空保持不变`
      : "请输入 Lucky 后台登录密码";
    $("luckyTwofa").value = "";
    $("luckyTwofa").placeholder = s.lucky_twofa_set
      ? "已保存验证码，留空保持不变"
      : "如已开启 2FA，请输入 6 位动态验证码";
    $("luckyListenPort").value = templateValue(s, "lucky_listen_port", "");
    populateListeners();
    $("luckyDdnsTaskKey").dataset.ready = "false";
    populateDdnsTasks();
    $("natfrpTunnelNode").dataset.ready = "false";
    populateNodes();
    populateTunnelType();
    $("natfrpBaseUrl").value = templateValue(s, "natfrp_base_url", "https://api.natfrp.com/v4");
    $("natfrpToken").value = "";
    $("natfrpToken").placeholder = s.natfrp_token_set
      ? `已保存（${s.natfrp_token_hint}），留空保持不变`
      : "请输入 natfrp 访问密钥";

    $("natfrpServiceEnabled").checked = Boolean(s.natfrp_service_enabled);
    $("natfrpServiceContainer").value = templateValue(s, "natfrp_service_container", "natfrp-service");
    $("natfrpServiceConfigPath").value = templateValue(s, "natfrp_service_config_path", "/config/natfrp/config.json");

    const luckyState = $("luckyConfigState");
    luckyState.textContent = s.lucky_configured ? "已配置" : "未配置";
    luckyState.classList.toggle("configured", Boolean(s.lucky_configured));
    const natfrpState = $("natfrpConfigState");
    natfrpState.textContent = s.natfrp_token_set ? "已配置" : "未配置";
    natfrpState.classList.toggle("configured", Boolean(s.natfrp_token_set));

    const serviceState = $("natfrpServiceConfigState");
    const serviceEnabled = Boolean(s.natfrp_service_enabled);
    const serviceConfigured = Boolean(s.natfrp_service_configured);
    serviceState.textContent = serviceEnabled
      ? (serviceConfigured ? "已启用" : "已启用 · 配置不完整")
      : "未启用";
    serviceState.classList.toggle("configured", serviceEnabled && serviceConfigured);
  }

  async function loadSettings() {
    state.settings = await api("/api/settings");
    renderSettings();
    await loadVariables(false);
  }

  function populateListeners() {
    const select = $("luckyRuleKey");
    if (!select) return;
    const selected = templateValue(state.settings || {}, "lucky_rule_key", "");
    select.innerHTML = "";
    const auto = document.createElement("option");
    auto.value = "";
    auto.textContent = "自动选择（优先 443 / HTTPS 监听器）";
    select.appendChild(auto);
    const seen = new Set([""]);
    for (const listener of state.listeners) {
      const option = document.createElement("option");
      option.value = listener.rule_key;
      const flags = [];
      if (listener.listen_port) flags.push(`:${listener.listen_port}`);
      if (listener.tls) flags.push("HTTPS");
      if (!listener.enabled) flags.push("已停用");
      option.textContent = `${listener.name || "未命名监听器"}${flags.length ? " · " + flags.join(" · ") : ""} [${listener.rule_key}]`;
      option.disabled = !listener.enabled;
      select.appendChild(option);
      seen.add(listener.rule_key);
    }
    if (selected && !seen.has(selected)) {
      const current = document.createElement("option");
      current.value = selected;
      current.textContent = `${selected}（${isTemplateText(selected) ? "当前模板" : "当前配置"}）`;
      select.appendChild(current);
    }
    select.value = selected;
  }

  async function loadListeners(showError = false) {
    if (!state.settings?.lucky_configured) {
      state.listeners = [];
      populateListeners();
      return;
    }
    try {
      const data = await api("/api/lucky/listeners");
      state.listeners = data.items || [];
      populateListeners();
    } catch (error) {
      state.listeners = [];
      populateListeners();
      if (showError) toast(error.message, "error");
    }
  }

  function populateDdnsTasks() {
    const select = $("luckyDdnsTaskKey");
    if (!select) return;
    const preserve = select.dataset.ready === "true";
    const selected = preserve
      ? select.value
      : templateValue(state.settings || {}, "lucky_ddns_task_key", "");
    select.innerHTML = "";
    const auto = document.createElement("option");
    auto.value = "";
    auto.textContent = state.settings?.lucky_configured
      ? "未选择（Lucky 仅一个任务时自动使用）"
      : "先配置 Lucky 管理员账号";
    select.appendChild(auto);
    const seen = new Set([""]);
    for (const task of state.ddnsTasks) {
      const option = document.createElement("option");
      option.value = task.task_key;
      const flags = [`${Number(task.cname_count || 0)} 条 CNAME`];
      if (Number(task.record_count || 0) > Number(task.cname_count || 0)) {
        flags.push(`${Number(task.record_count || 0)} 条记录`);
      }
      if (!task.enabled) flags.push("已停用");
      option.textContent = `${task.name || "未命名任务"} · ${flags.join(" · ")}`;
      select.appendChild(option);
      seen.add(task.task_key);
    }
    if (selected && !seen.has(selected)) {
      const current = document.createElement("option");
      current.value = selected;
      current.textContent = `${selected}（${isTemplateText(selected) ? "当前模板" : "当前配置"}）`;
      select.appendChild(current);
    }
    select.value = selected;
    select.dataset.ready = "true";
  }

  async function loadDdnsTasks(showError = false) {
    if (!state.settings?.lucky_configured) {
      state.ddnsTasks = [];
      populateDdnsTasks();
      return;
    }
    try {
      const data = await api("/api/lucky/ddns-tasks");
      state.ddnsTasks = data.items || [];
      populateDdnsTasks();
    } catch (error) {
      state.ddnsTasks = [];
      populateDdnsTasks();
      if (showError) toast(error.message, "error");
    }
  }

  async function saveLucky(showSuccess = true) {
    const payload = {
      lucky_base_url: $("luckyBaseUrl").value.trim(),
      lucky_account: $("luckyAccount").value.trim(),
      lucky_rule_key: $("luckyRuleKey").value,
      lucky_listen_port: $("luckyListenPort").value.trim(),
      lucky_ddns_task_key: $("luckyDdnsTaskKey").value,
    };
    const password = $("luckyPassword").value;
    if (password.trim()) payload.lucky_password = password;
    const twofa = $("luckyTwofa").value.trim();
    if (twofa) payload.lucky_twofa_code = twofa;
    state.settings = await api("/api/settings", { method: "PUT", body: payload });
    renderSettings();
    await Promise.all([loadListeners(false), loadDdnsTasks(false)]);
    if (showSuccess) toast("Lucky 配置已保存", "success");
    return state.settings;
  }

  async function clearLuckyCredentials() {
    if (
      !window.confirm(
        "确定清除已保存的 Lucky 账号、密码、2FA 验证码和登录状态？"
      )
    ) {
      return;
    }
    const button = $("clearLuckyCredsBtn");
    setBusy(button, true, "清除中…");
    try {
      state.settings = await api("/api/settings", {
        method: "PUT",
        body: { clear_lucky_credentials: true },
      });
      state.listeners = [];
      state.ddnsTasks = [];
      renderSettings();
      showInline("luckyTestResult", true, "已清除 Lucky 账号凭据，请重新填写账号与密码。");
      toast("已清除 Lucky 凭据", "success");
    } catch (error) {
      showInline("luckyTestResult", false, error.message);
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  async function saveNatfrp(showSuccess = true) {
    const payload = {
      natfrp_base_url: $("natfrpBaseUrl").value.trim(),
      natfrp_tunnel_node: $("natfrpTunnelNode").value,
      natfrp_tunnel_type: $("natfrpTunnelType").value,
    };
    const token = $("natfrpToken").value.trim();
    if (token) payload.natfrp_token = token;
    state.settings = await api("/api/settings", { method: "PUT", body: payload });
    renderSettings();
    await Promise.all([loadNodes(false), loadGroups(false)]);
    if (showSuccess) toast("natfrp 配置已保存", "success");
    return state.settings;
  }

  function natfrpServicePayload() {
    return {
      natfrp_service_enabled: $("natfrpServiceEnabled").checked,
      natfrp_service_container: $("natfrpServiceContainer").value.trim(),
      natfrp_service_config_path: $("natfrpServiceConfigPath").value.trim(),
    };
  }

  async function saveNatfrpService(showSuccess = true) {
    state.settings = await api("/api/settings", {
      method: "PUT",
      body: natfrpServicePayload(),
    });
    renderSettings();
    if (showSuccess) toast("natfrp 启动器服务配置已保存", "success");
    return state.settings;
  }

  async function testNatfrpService() {
    const button = $("testNatfrpServiceBtn");
    setBusy(button, true, "测试中…");
    try {
      await saveNatfrpService(false);
      const result = await api("/api/providers/test/natfrp-service", { method: "POST" });
      showInline(
        "natfrpServiceTestResult",
        result.ok,
        result.message || (result.ok ? "连接成功" : "连接失败")
      );
      toast(
        result.message || (result.ok ? "natfrp 启动器连接成功" : "natfrp 启动器连接失败"),
        result.ok ? "success" : "error",
        7000
      );
    } catch (error) {
      showInline("natfrpServiceTestResult", false, error.message);
      toast(error.message, "error", 9000);
    } finally {
      setBusy(button, false);
    }
  }

  async function testLucky() {
    const button = $("testLuckyBtn");
    setBusy(button, true, "测试中…");
    try {
      await saveLucky(false);
      const result = await api("/api/providers/test/lucky", { method: "POST" });
      showInline("luckyTestResult", result.ok, result.message || (result.ok ? "连接成功" : "连接失败"));
      toast(result.message || (result.ok ? "Lucky 连接成功" : "Lucky 连接失败"), result.ok ? "success" : "error");
      if (result.ok) await Promise.all([loadListeners(false), loadDdnsTasks(false)]);
    } catch (error) {
      showInline("luckyTestResult", false, error.message);
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  async function testNatfrp() {
    const button = $("testNatfrpBtn");
    setBusy(button, true, "测试中…");
    try {
      await saveNatfrp(false);
      const result = await api("/api/providers/test/natfrp", { method: "POST" });
      showInline("natfrpTestResult", result.ok, result.message || (result.ok ? "连接成功" : "连接失败"));
      toast(result.message || (result.ok ? "natfrp 连接成功" : "natfrp 连接失败"), result.ok ? "success" : "error");
      if (result.ok) await Promise.all([loadNodes(false), loadGroups(false)]);
    } catch (error) {
      showInline("natfrpTestResult", false, error.message);
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  // -------------------------------------------------------------------- nodes
  async function loadNodes(showError = false) {
    const hint = $("nodeHint");
    if (!state.settings?.natfrp_token_set) {
      state.nodes = [];
      populateNodes();
      if (hint) hint.textContent = "配置访问密钥后加载节点列表。";
      return;
    }
    if (hint) hint.textContent = "正在加载节点列表…";
    try {
      const data = await api("/api/natfrp/nodes");
      state.nodes = data.items || [];
      populateNodes();
      if (hint) {
        hint.textContent = state.nodes.length
          ? `已加载 ${state.nodes.length} 个节点；所有分组隧道将使用所选节点，不可用节点已标注。`
          : "平台未返回可用节点，无法创建新隧道。";
      }
    } catch (error) {
      state.nodes = [];
      populateNodes();
      if (hint) hint.textContent = "节点列表加载失败，请检查访问密钥或网络后重试。";
      if (showError) toast(error.message, "error");
    }
  }

  function populateNodes() {
    const select = $("natfrpTunnelNode");
    if (!select) return;
    const preserve = select.dataset.ready === "true";
    const selected = preserve
      ? select.value
      : templateValue(state.settings || {}, "natfrp_tunnel_node", "");
    select.innerHTML = "";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "请选择自动隧道节点（保存后生效）";
    select.appendChild(placeholder);
    const seen = new Set([""]);
    for (const node of state.nodes) {
      const option = document.createElement("option");
      option.value = String(node.id);
      const tags = [];
      if (node.host) tags.push(node.host);
      if (node.offline) tags.push("离线");
      if (node.allow_new === false) tags.push("不可新建");
      if (node.udp) tags.push("支持 UDP");
      option.textContent = `${node.name || "节点"} · ID ${node.id}${tags.length ? " · " + tags.join(" · ") : ""}`;
      option.disabled = Boolean(node.offline) || node.allow_new === false;
      select.appendChild(option);
      seen.add(String(node.id));
    }
    if (selected && !seen.has(String(selected))) {
      const current = document.createElement("option");
      current.value = String(selected);
      current.textContent = `${selected}（${isTemplateText(selected) ? "当前模板" : "当前配置"}，不在可用节点列表中）`;
      select.appendChild(current);
    }
    select.value = String(selected || "");
    select.dataset.ready = "true";
  }

  // ----------------------------------------------------------------- mappings
  function mappingStatus(mapping) {
    if (!mapping.enabled) return { label: "已停用", cls: "" };
    switch (mapping.last_sync_status) {
      case "success":
        return { label: "已同步", cls: "success" };
      case "partial":
        return { label: "部分成功", cls: "partial" };
      case "error":
        return { label: "同步失败", cls: "error" };
      default:
        return { label: "待同步", cls: "warning" };
    }
  }

  function renderMappingCard(mapping) {
    const status = mappingStatus(mapping);
    const targetHost = mapping.local_ip.includes(":") ? `[${mapping.local_ip}]` : mapping.local_ip;
    const computedTarget = `http://${targetHost}:${mapping.local_port}`;
    const rawTarget = String(mapping.lucky_target || "").trim();
    const target = rawTarget || computedTarget;
    const domains = (mapping.domains || []).map((domain) => {
      const stateName = connectivityStateFor(domain);
      return `<span class="domain-chip" title="${escapeHtml(connectivityTooltip(domain))}"><span class="connectivity-dot ${escapeHtml(stateName)}" aria-hidden="true"></span>${escapeHtml(domain)}</span>`;
    }).join("");
    const external = mappingConnectivitySummary(mapping);

    let luckyDetail = "未启用";
    if (mapping.lucky_enabled) {
      if (!mapping.enabled) luckyDetail = "映射已停用";
      else if (mapping.lucky_route_key) {
        luckyDetail = `监听器 ${mapping.lucky_rule_key || "—"} · 路由 ${mapping.lucky_route_key}`;
      } else luckyDetail = "待同步创建路由";
    }

    let natfrpDetail = "未启用";
    if (mapping.natfrp_enabled) {
      if (!mapping.enabled) {
        natfrpDetail = "映射已停用";
      } else {
        const domainSet = new Set((mapping.domains || []).map((domain) => String(domain).toLowerCase()));
        const matchesDomains = (group) =>
          (group.domains || []).some((domain) => domainSet.has(String(domain).toLowerCase()));
        const observedMatches = observedGroups().filter(matchesDomains);
        const synced = (state.groups?.items || []).filter(matchesDomains);
        const planned = (state.groups?.plan || []).filter(matchesDomains);
        const visible = observedMatches.length
          ? observedMatches
          : synced.length
            ? synced
            : planned;
        const showingObserved = observedMatches.length > 0;
        if (visible.length) {
          const pending =
            !showingObserved &&
            planned.some(
              (plan) => !synced.some((group) => Number(group.slot) === Number(plan.slot))
            );
          const labels = visible.map((group) => {
            const host = group.frp_domain ? `（${group.frp_domain}）` : "";
            const serial = group.tunnel_id ? `#${group.tunnel_id} · ` : "";
            return `${serial}${group.name}${host}`;
          });
          const prefix = showingObserved ? "平台现有" : pending ? "待同步分组" : "自动分组";
          natfrpDetail = `${prefix}：${labels.join("、")}`;
        } else if (!state.groups?.node && !observedGroups().length) {
          natfrpDetail = "待同步：请先在服务配置选择 natfrp 节点";
        } else {
          const tunnelType = String(
            state.groups?.tunnel_type || state.settings?.natfrp_tunnel_type || "https"
          ).toUpperCase();
          natfrpDetail = `待同步分组（每 3 个域名一条 ${tunnelType} 隧道）`;
        }
      }
    }

    const noteClass = ["error", "partial"].includes(mapping.last_sync_status)
      ? "error"
      : mapping.last_sync_status === "success"
        ? "success"
        : "";
    const syncText = mapping.last_sync_at
      ? `最近同步 ${formatTime(mapping.last_sync_at)}${mapping.last_sync_message ? ` · ${mapping.last_sync_message}` : ""}`
      : "尚未同步";

    return `
      <article class="mapping-card ${mapping.enabled ? "" : "disabled"}" data-mapping-id="${mapping.id}">
        <div class="card-head">
          <div class="card-title">
            <h3 title="${escapeHtml(mapping.name)}">${escapeHtml(mapping.name)}</h3>
            <div class="domain-chips">${domains}</div>
          </div>
          <span class="status-pill ${status.cls}">${status.label}</span>
        </div>
        <div class="target-row">
          <span class="arrow">${rawTarget ? "Lucky 原目标 →" : "内网目标 →"}</span>
          <span class="target">${escapeHtml(target)}</span>
        </div>
        <div class="provider-rows">
          <div class="provider-row ${mapping.lucky_enabled ? "" : "off"}">
            <span class="dot"></span>
            <span class="p-name">Lucky</span>
            <span class="p-detail">${escapeHtml(luckyDetail)}</span>
          </div>
          <div class="provider-row natfrp ${mapping.natfrp_enabled ? "" : "off"}">
            <span class="dot"></span>
            <span class="p-name">natfrp</span>
            <span class="p-detail">${escapeHtml(natfrpDetail)}</span>
          </div>
          <div class="provider-row external ${escapeHtml(external.state)}">
            <span class="dot"></span>
            <span class="p-name">外网</span>
            <span class="p-detail">${escapeHtml(external.label)}</span>
          </div>
        </div>
        <div class="sync-note ${noteClass}">${escapeHtml(syncText)}</div>
        <div class="card-actions">
          <button class="btn ghost small" type="button" data-action="sync" data-id="${mapping.id}">同步</button>
          <button class="btn ghost small" type="button" data-action="edit" data-id="${mapping.id}">编辑</button>
          <button class="btn danger small" type="button" data-action="delete" data-id="${mapping.id}">删除</button>
        </div>
      </article>
    `;
  }

  function renderMappings() {
    renderDomainStatusSummary();
    renderGroupTable();
    const list = $("mappingList");
    const empty = $("mappingEmpty");
    if (!state.mappings.length) {
      list.innerHTML = "";
      list.classList.add("hidden");
      empty.classList.remove("hidden");
      return;
    }
    list.classList.remove("hidden");
    empty.classList.add("hidden");
    list.innerHTML = state.mappings.map(renderMappingCard).join("");
  }

  function renderGroupTable() {
    const rowsEl = $("natfrpGroupRows");
    if (!rowsEl) return;
    const data = state.groups || { items: [], observed: [], plan: [] };
    const plan = [...(data.plan || [])].sort((a, b) => Number(a.slot) - Number(b.slot));
    const items = data.items || [];
    const observed = data.observed || [];
    const rows = [];
    if (observed.length) {
      for (const group of observed) {
        for (const domain of group.domains || []) {
          const tunnel = `<span class="tunnel-id">#${escapeHtml(group.tunnel_id)}</span> ${escapeHtml(group.name || "—")}`;
          const frp = group.frp_domain
            ? `<code>${escapeHtml(group.frp_domain)}</code>`
            : '<span class="pending">未知</span>';
          rows.push(`
            <tr>
              <td><code>${escapeHtml(domain)}</code></td>
              <td>${escapeHtml(mappingNameForDomain(domain))}</td>
              <td>${connectivityPill(domain)}</td>
              <td>${tunnel}</td>
              <td>${frp}</td>
            </tr>
          `);
        }
      }
    } else {
      for (const group of plan) {
        const actual = items.find((item) => Number(item.slot) === Number(group.slot));
        for (const domain of group.domains || []) {
          const tunnel = actual?.tunnel_id
            ? `<span class="tunnel-id">#${escapeHtml(actual.tunnel_id)}</span> ${escapeHtml(actual.name || group.name)}`
            : `<span class="pending">待同步</span> ${escapeHtml(group.name)}`;
          const frp = actual?.frp_domain
            ? `<code>${escapeHtml(actual.frp_domain)}</code>`
            : '<span class="pending">待同步</span>';
          rows.push(`
            <tr>
              <td><code>${escapeHtml(domain)}</code></td>
              <td>${escapeHtml(mappingNameForDomain(domain))}</td>
              <td>${connectivityPill(domain)}</td>
              <td>${tunnel}</td>
              <td>${frp}</td>
            </tr>
          `);
        }
      }
    }
    rowsEl.innerHTML = rows.join("");
    const empty = !rows.length;
    $("natfrpGroupEmpty").classList.toggle("hidden", !empty);
    $("natfrpGroupTableWrap").classList.toggle("hidden", empty);
    const node = data.node || "";
    const port = data.local_port || "";
    const tunnelType = String(
      data.tunnel_type || state.settings?.natfrp_tunnel_type || "https"
    ).toUpperCase();
    if (observed.length) {
      const nodeIds = [
        ...new Set(observed.map((item) => String(item.node || "")).filter(Boolean)),
      ];
      const hosts = [
        ...new Set(observed.map((item) => item.frp_domain).filter(Boolean)),
      ];
      $("natfrpGroupNode").textContent = nodeIds.length
        ? `平台节点 ${nodeIds.join("、")}${port ? ` · 本地 127.0.0.1:${port}` : ""}`
        : port
          ? `本地 127.0.0.1:${port}`
          : "平台现有隧道";
      const summary = `平台现有 ${observed.length} 条隧道、${rows.length} 个域名`;
      const planText = plan.length
        ? `同步后将按规则重组为 ${plan.length} 条 ${tunnelType} 隧道`
        : "当前没有启用的本地 natfrp 映射参与分组";
      $("natfrpGroupSummary").textContent = `${summary}；${planText}${hosts.length ? `；当前 FRP 域名 ${hosts.join("、")}` : ""}`;
      return;
    }
    const hosts = [
      ...new Set(
        items
          .filter((item) => String(item.node || "") === String(node))
          .map((item) => item.frp_domain)
          .filter(Boolean)
      ),
    ];
    $("natfrpGroupNode").textContent = node
      ? `节点 ${node}${port ? ` · 本地 127.0.0.1:${port}` : ""}`
      : "未选择节点";
    $("natfrpGroupSummary").textContent = plan.length
      ? `共 ${rows.length} 个本地域名，每 3 个一组（${plan.length} 条 ${tunnelType} 隧道）${hosts.length ? `；当前 FRP 域名 ${hosts.join("、")}` : ""}`
      : `启用 natfrp 的域名去重排序后，每 3 个域名自动归为一条 ${tunnelType} 隧道。`;
  }

  async function loadGroups(showError = false) {
    try {
      state.groups = await api("/api/natfrp/groups");
      renderMappings();
      updateStats();
    } catch (error) {
      if (showError) toast(error.message, "error");
    }
  }

  async function loadDomainStatuses({ silent = false } = {}) {
    window.clearTimeout(statusRefreshTimer);
    statusRefreshTimer = null;
    const requestId = ++statusRequestSeq;
    state.statusLoading = true;
    state.statusError = "";
    renderMappings();
    try {
      const data = await api("/api/domains/status");
      if (requestId !== statusRequestSeq) return false;
      const map = {};
      for (const item of data.domains || []) {
        if (item?.domain) map[String(item.domain).toLowerCase()] = item;
      }
      state.domainStatus = map;
      state.statusSummary = data.summary || null;
      state.statusCheckedAt = data.checked_at || "";
      state.statusLoaded = true;
      return true;
    } catch (error) {
      if (requestId !== statusRequestSeq) return false;
      state.statusError = error.message;
      if (!silent) toast(`外网状态检测失败：${error.message}`, "error");
      return false;
    } finally {
      if (requestId === statusRequestSeq) {
        state.statusLoading = false;
        renderMappings();
      }
    }
  }

  function updateStats() {
    const mappings = state.mappings;
    $("statTotal").textContent = String(mappings.length);
    $("statEnabled").textContent = String(mappings.filter((m) => m.enabled).length);
    $("statLucky").textContent = String(
      mappings.filter((m) => m.enabled && m.lucky_enabled).length
    );
    $("statNatfrp").textContent = String(currentGroups().length);
    const errors = mappings.filter(
      (m) => m.enabled && ["error", "partial"].includes(m.last_sync_status)
    ).length;
    $("statErrors").textContent = String(errors);
    $("statErrorCard").classList.toggle("danger", errors > 0);
  }

  async function loadMappings({ silent = false } = {}) {
    if (!silent && !state.mappings.length) {
      $("mappingEmpty").classList.add("hidden");
      $("mappingList").classList.remove("hidden");
      $("mappingList").innerHTML =
        '<div class="loading-card"></div><div class="loading-card"></div>';
    }
    try {
      const data = await api("/api/mappings");
      state.mappings = data.items || [];
      renderMappings();
      updateStats();
    } catch (error) {
      toast(error.message, "error");
      if (!state.mappings.length) {
        $("mappingList").innerHTML = "";
        $("mappingList").classList.add("hidden");
        $("mappingEmpty").classList.remove("hidden");
      }
    }
  }

  async function refreshAfterChange() {
    await Promise.all([loadMappings({ silent: true }), loadLogs({ silent: true })]);
    await loadGroups(false);
    scheduleDomainStatusRefresh();
  }

  async function syncOne(mappingId, button) {
    setBusy(button, true, "同步中…");
    try {
      const data = await api(`/api/mappings/${mappingId}/sync`, { method: "POST" });
      handleSyncOutcome(data.sync, "同步完成");
      notifyPool(data);
    } catch (error) {
      notifyPool(error.data);
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
      await refreshAfterChange();
    }
  }

  async function deleteMapping(mappingId, button) {
    const mapping = state.mappings.find((item) => item.id === mappingId);
    if (!mapping) return;
    const confirmed = window.confirm(
      `确定删除映射「${mapping.name}」吗？\n\n将清理 Lucky 路由并重新分组 natfrp 隧道（释放其域名），远端清理失败时映射会保留为停用状态。`
    );
    if (!confirmed) return;
    setBusy(button, true, "删除中…");
    try {
      const data = await api(`/api/mappings/${mappingId}`, { method: "DELETE" });
      toast("映射已删除", "success");
      if (data.sync?.message) toast(`清理结果：${data.sync.message}`, "info", 5000);
      notifyPool(data);
    } catch (error) {
      toast(error.message, "error", 9000);
      if (error.data?.sync?.message) {
        toast(`清理详情：${error.data.sync.message}`, "error", 9000);
      }
      notifyPool(error.data);
    } finally {
      setBusy(button, false);
      await refreshAfterChange();
    }
  }

  async function syncAll() {
    const button = $("syncAllBtn");
    setBusy(button, true, "同步中…");
    try {
      const data = await api("/api/sync", { method: "POST" });
      const summary = data.summary || { total: 0, success: 0, partial: 0, error: 0 };
      if (!summary.total) {
        toast("当前没有可同步的映射", "info");
      } else {
        const message = `同步完成：共 ${summary.total} 个，成功 ${summary.success}，部分成功 ${summary.partial}，失败 ${summary.error}`;
        const type = summary.error ? "error" : summary.partial ? "warning" : "success";
        toast(message, type, 7000);
        const failed = (data.results || []).find((item) => item.status !== "success");
        if (failed) {
          toast(`首个异常：${failed.name} · ${failed.message}`, type === "success" ? "warning" : type, 9000);
        }
      }
      notifyPool(data);
    } catch (error) {
      notifyPool(error.data);
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
      await refreshAfterChange();
    }
  }

  async function importMappings() {
    const button = $("importMappingsBtn");
    const report = $("importReport");
    if (
      !window.confirm(
        "从 Lucky 与 natfrp 查询已有域名配置并导入本地吗？\n\n只会读取远端并新增本地映射，同时把 natfrp 当前隧道匹配到本地映射，已有域名不会被覆盖。导入后需要点击同步，才会按全局规则接管和调整远端配置。"
      )
    ) {
      return;
    }
    setBusy(button, true, "读取平台配置中…");
    try {
      const data = await api("/api/mappings/import", { method: "POST" });
      await refreshAfterChange();
      const lucky = data.lucky || {};
      const natfrp = data.natfrp || {};
      const skipped = data.skipped || [];
      const lines = [
        `已导入 ${data.created_count || 0} 条映射，跳过 ${skipped.length} 条`,
        `Lucky：${lucky.listener_name || "—"}${lucky.listen_port ? ` :${lucky.listen_port}` : ""}（读取 ${lucky.route_count || 0} 条路由）`,
        `natfrp：${natfrp.tunnel_count || 0} 条关联隧道、${natfrp.domain_count || 0} 个域名${natfrp.local_port ? `（Lucky 本地端口 :${natfrp.local_port}）` : ""}，匹配本地映射 ${natfrp.matched_mapping_count || 0} 条`,
      ];
      if (skipped.length) {
        lines.push("");
        lines.push("跳过项：");
        for (const item of skipped.slice(0, 12)) {
          const label = item.domains?.length
            ? `${item.name}（${item.domains.join("、")}）`
            : item.name;
          lines.push(`· ${label}：${item.reason}`);
        }
        if (skipped.length > 12) lines.push(`· 其余 ${skipped.length - 12} 条已省略`);
      }
      if ((data.warnings || []).length) {
        lines.push("");
        for (const warning of data.warnings) lines.push(`提示：${warning}`);
      }
      lines.push("");
      if (natfrp.tunnel_count) {
        lines.push("natfrp 当前隧道已保存为待同步快照；点击同步后才会接管现有隧道、重分组并维护 Lucky DDNS CNAME。");
      } else {
        lines.push("导入只写入本地数据库；点击同步后才会按全局规则调整远端配置。");
      }
      report.textContent = lines.join("\n");
      report.classList.remove("hidden", "ok", "fail");
      if (data.created_count) report.classList.add("ok");
      toast(
        `平台导入完成：新增 ${data.created_count || 0} 条映射，匹配 ${natfrp.matched_mapping_count || 0} 条本地映射，跳过 ${skipped.length} 条`,
        data.created_count ? "success" : "info",
        6500
      );
    } catch (error) {
      report.textContent = `平台导入失败：${error.message}`;
      report.classList.remove("hidden", "ok");
      report.classList.add("fail");
      toast(error.message, "error", 9000);
    } finally {
      setBusy(button, false);
    }
  }

  // --------------------------------------------------------------------- logs
  function renderLogs() {
    const list = $("logList");
    const empty = $("logEmpty");
    if (!state.logs.length) {
      list.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");
    list.innerHTML = state.logs
      .map((log) => {
        const providers = {
          lucky: ["Lucky", "lucky"],
          natfrp: ["natfrp", "natfrp"],
          "natfrp-service": ["启动器", "service"],
          import: ["平台导入", "import"],
        };
        const [provider, providerClass] = providers[log.provider] || [
          log.provider || "系统",
          "import",
        ];
        return `
          <div class="log-row">
            <div class="log-time">${escapeHtml(formatTime(log.created_at))}</div>
            <div class="log-provider"><span class="badge ${providerClass}">${escapeHtml(provider)}</span></div>
            <div class="log-action">
              <span class="badge ${log.ok ? "ok" : "fail"}">${log.ok ? "成功" : "失败"}</span>
              ${escapeHtml(log.action)}
            </div>
            <div class="log-message">${escapeHtml(log.message)}</div>
            <div class="log-mapping">${escapeHtml(log.mapping_name || "—")}</div>
          </div>
        `;
      })
      .join("");
  }

  async function loadLogs({ silent = false } = {}) {
    try {
      const data = await api("/api/logs?limit=200");
      state.logs = data.items || [];
      renderLogs();
    } catch (error) {
      if (!silent) toast(error.message, "error");
    }
  }

  // ------------------------------------------------------------------ modal
  function openMappingDialog(mappingId = null) {
    const mapping = mappingId
      ? state.mappings.find((item) => item.id === mappingId)
      : null;
    if (mappingId && !mapping) {
      toast("未找到该映射，请刷新后重试", "error");
      return;
    }
    $("mappingForm").reset();
    $("mappingId").value = mapping ? String(mapping.id) : "";
    $("mappingDialogTitle").textContent = mapping ? "编辑映射" : "新建映射";
    $("saveMappingBtn").textContent = mapping ? "保存并同步" : "创建并同步";

    if (mapping) {
      $("mappingName").value = rawTemplate(mapping, "name") ?? mapping.name ?? "";
      $("mappingDomains").value = rawTemplate(mapping, "domains") ?? (mapping.domains || []).join("\n");
      $("mappingLocalIp").value = rawTemplate(mapping, "local_ip") ?? mapping.local_ip ?? "127.0.0.1";
      $("mappingLocalPort").value = rawTemplate(mapping, "local_port") ?? String(mapping.local_port ?? "");
      $("mappingEnabled").checked = Boolean(mapping.enabled);
      $("mappingLuckyEnabled").checked = Boolean(mapping.lucky_enabled);
      $("mappingNatfrpEnabled").checked = Boolean(mapping.natfrp_enabled);
    } else {
      $("mappingEnabled").checked = true;
      $("mappingLuckyEnabled").checked = true;
      $("mappingNatfrpEnabled").checked = true;
      $("mappingLocalIp").value = "127.0.0.1";
    }

    const rawHint = $("mappingRawTargetHint");
    const templateTarget = rawTemplate(mapping, "lucky_target");
    const rawTarget = String(mapping?.lucky_target || "").trim();
    if (templateTarget) {
      rawHint.textContent = `当前保留 Lucky 原始上游模板：${templateTarget}${rawTarget ? `（当前解析为 ${rawTarget}）` : ""}。变量更新后会自动重新解析；修改内网服务地址保存后将改用新地址。`;
      rawHint.classList.remove("hidden");
    } else if (rawTarget) {
      rawHint.textContent = `当前保留 Lucky 原始上游：${rawTarget}。不改服务地址时保存会沿用该值；地址变化后改用新的 IP:端口。`;
      rawHint.classList.remove("hidden");
    } else {
      rawHint.textContent = "";
      rawHint.classList.add("hidden");
    }

    const dialog = $("mappingDialog");
    if (!dialog.open) dialog.showModal();
  }

  function closeMappingDialog() {
    const dialog = $("mappingDialog");
    if (dialog.open) dialog.close();
  }

  async function submitMapping(event) {
    event.preventDefault();
    const id = Number($("mappingId").value || 0);
    const payload = {
      name: $("mappingName").value.trim(),
      domains: $("mappingDomains").value,
      local_ip: $("mappingLocalIp").value.trim(),
      local_port: $("mappingLocalPort").value.trim(),
      enabled: $("mappingEnabled").checked,
      lucky_enabled: $("mappingLuckyEnabled").checked,
      natfrp_enabled: $("mappingNatfrpEnabled").checked,
      auto_sync: true,
    };
    const button = $("saveMappingBtn");
    setBusy(button, true, "保存并同步中…");
    try {
      const data = await api(id ? `/api/mappings/${id}` : "/api/mappings", {
        method: id ? "PUT" : "POST",
        body: payload,
      });
      closeMappingDialog();
      await refreshAfterChange();
      handleSyncOutcome(data.sync, id ? "映射已更新" : "映射已创建");
      notifyPool(data);
    } catch (error) {
      toast(error.message, "error", 9000);
      notifyPool(error.data);
    } finally {
      setBusy(button, false);
    }
  }

  // --------------------------------------------------------------------- tabs
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab").forEach((button) => {
      const active = button.dataset.tab === tab;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tab}`);
    });
    if (tab === "logs") loadLogs({ silent: false });
    if (tab === "settings") {
      loadListeners(false);
      loadNodes(false);
      loadDdnsTasks(false);
    }
  }

  async function refreshAll() {
    const button = $("refreshBtn");
    setBusy(button, true, "刷新中…");
    try {
      await loadSettings();
      await Promise.all([
        loadMappings({ silent: true }),
        loadLogs({ silent: true }),
        loadListeners(false),
        loadNodes(false),
        loadDdnsTasks(false),
      ]);
      await loadGroups(false);
      loadDomainStatuses({ silent: true });
      toast("数据已刷新", "success", 2500);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  // -------------------------------------------------------------------- events
  function bindEvents() {
    document.querySelectorAll(".tab").forEach((button) => {
      button.addEventListener("click", () => switchTab(button.dataset.tab));
    });
    $("refreshBtn").addEventListener("click", refreshAll);
    $("statusRefreshBtn").addEventListener("click", async () => {
      const button = $("statusRefreshBtn");
      button.disabled = true;
      try {
        const ok = await loadDomainStatuses({ silent: false });
        if (ok) toast("外网状态已更新", "success", 2200);
      } finally {
        button.disabled = false;
      }
    });
    $("syncAllBtn").addEventListener("click", syncAll);
    $("importMappingsBtn").addEventListener("click", importMappings);
    $("addMappingBtn").addEventListener("click", () => openMappingDialog(null));
    $("emptyGotoSettings").addEventListener("click", () => switchTab("settings"));

    $("addVariableBtn").addEventListener("click", () => {
      if (state.variables.length >= 200) {
        toast("全局变量最多配置 200 个", "error");
        return;
      }
      state.variables.push({ name: "", value: "" });
      renderVariables();
      const inputs = $("variableRows").querySelectorAll(".variable-name");
      inputs[inputs.length - 1]?.focus();
    });
    $("variableRows").addEventListener("input", (event) => {
      const row = event.target.closest(".variable-row");
      if (!row) return;
      const index = Number(row.dataset.index);
      const item = state.variables[index];
      if (!item) return;
      if (event.target.classList.contains("variable-name")) item.name = event.target.value;
      else if (event.target.classList.contains("variable-value")) item.value = event.target.value;
    });
    $("variableRows").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-action='remove-variable']");
      if (!button) return;
      const row = button.closest(".variable-row");
      const index = Number(row?.dataset.index);
      if (!Number.isInteger(index)) return;
      state.variables.splice(index, 1);
      renderVariables();
    });
    $("variablesForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("saveVariablesBtn");
      setBusy(button, true, "保存中…");
      try {
        await saveVariables();
      } catch (error) {
        showInline("variablesResult", false, error.message);
        toast(error.message, "error", 9000);
      } finally {
        setBusy(button, false);
      }
    });

    $("luckyForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("saveLuckyBtn");
      setBusy(button, true, "保存中…");
      try {
        await saveLucky(true);
      } catch (error) {
        showInline("luckyTestResult", false, error.message);
        toast(error.message, "error");
      } finally {
        setBusy(button, false);
      }
    });
    $("testLuckyBtn").addEventListener("click", testLucky);
    $("clearLuckyCredsBtn").addEventListener("click", clearLuckyCredentials);
    $("refreshListenersBtn").addEventListener("click", async () => {
      await loadListeners(true);
      toast("监听器列表已刷新", "info", 2200);
    });
    $("refreshDdnsTasksBtn").addEventListener("click", async () => {
      await loadDdnsTasks(true);
      toast("动态域名任务已刷新", "info", 2200);
    });
    $("refreshNodesBtn").addEventListener("click", async () => {
      await loadNodes(true);
      toast("节点列表已刷新", "info", 2200);
    });
    $("natfrpForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("saveNatfrpBtn");
      setBusy(button, true, "保存中…");
      try {
        await saveNatfrp(true);
      } catch (error) {
        showInline("natfrpTestResult", false, error.message);
        toast(error.message, "error");
      } finally {
        setBusy(button, false);
      }
    });
    $("testNatfrpBtn").addEventListener("click", testNatfrp);

    $("natfrpServiceForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("saveNatfrpServiceBtn");
      setBusy(button, true, "保存中…");
      try {
        await saveNatfrpService(true);
      } catch (error) {
        showInline("natfrpServiceTestResult", false, error.message);
        toast(error.message, "error");
      } finally {
        setBusy(button, false);
      }
    });
    $("testNatfrpServiceBtn").addEventListener("click", testNatfrpService);

    $("mappingList").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-action]");
      if (!button) return;
      const id = Number(button.dataset.id);
      if (button.dataset.action === "edit") openMappingDialog(id);
      if (button.dataset.action === "sync") syncOne(id, button);
      if (button.dataset.action === "delete") deleteMapping(id, button);
    });

    $("mappingForm").addEventListener("submit", submitMapping);
    $("closeMappingDialog").addEventListener("click", closeMappingDialog);
    $("cancelMappingBtn").addEventListener("click", closeMappingDialog);
    $("mappingDialog").addEventListener("click", (event) => {
      if (event.target === $("mappingDialog")) closeMappingDialog();
    });

    $("refreshLogsBtn").addEventListener("click", async () => {
      await loadLogs({ silent: false });
      toast("日志已刷新", "info", 2200);
    });
  }

  async function init() {
    bindEvents();
    renderVariables();
    $("mappingEmpty").classList.add("hidden");
    $("mappingList").innerHTML =
      '<div class="loading-card"></div><div class="loading-card"></div>';
    try {
      await loadSettings();
    } catch (error) {
      toast(error.message, "error");
    }
    await Promise.all([
      loadMappings({ silent: true }),
      loadLogs({ silent: true }),
      loadListeners(false),
      loadNodes(false),
      loadDdnsTasks(false),
    ]);
    await loadGroups(false);
    loadDomainStatuses({ silent: true });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
