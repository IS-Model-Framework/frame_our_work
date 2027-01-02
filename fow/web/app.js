"use strict";
const $ = (selector) => document.querySelector(selector);
const content = $("#content"),
  dialog = $("#dialog");
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );

document.querySelectorAll("[data-icon]").forEach((el) => (el.outerHTML = icon(el.dataset.icon)));

function currentThemeMode() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function syncThemeControls() {
  const mode = currentThemeMode();
  const dark = mode === "dark";
  document.querySelectorAll('[data-action="set-theme"]').forEach((btn) => {
    const active = btn.dataset.themeMode === mode;
    btn.setAttribute("aria-pressed", String(active));
    btn.classList.toggle("active", active);
  });
  document.querySelectorAll("[data-theme-status]").forEach((el) => {
    el.textContent = `当前：${dark ? "深色模式" : "浅色模式"}`;
  });
}

async function setThemeMode(mode) {
  const nextDark = mode === "dark";
  const applyTheme = () => {
    const prev = document.documentElement.dataset.theme || "";
    if (nextDark) document.documentElement.dataset.theme = "dark";
    else delete document.documentElement.dataset.theme;
    syncThemeControls();
    return prev;
  };
  if (window.fowFeedback?.runOptimistic) {
    await window.fowFeedback.runOptimistic({
      apply: applyTheme,
      commit: () => {
        localStorage.setItem("fow.theme", nextDark ? "dark" : "light");
      },
      rollback: (prev) => {
        if (prev) document.documentElement.dataset.theme = prev;
        else delete document.documentElement.dataset.theme;
        syncThemeControls();
      },
      errorTitle: "主题偏好未能写入本机存储",
    });
  } else {
    applyTheme();
    try {
      localStorage.setItem("fow.theme", nextDark ? "dark" : "light");
    } catch (_) {}
  }
}
syncThemeControls();

const ui = {
  view: "home",
  id: null,
  tab: "trace",
  selected: null,
  works: [],
  assets: [],
  bots: [],
  botActivity: null,
  compareData: null,
  runLive: {},
  runEventFilter: "all",
  busy: false,
  busyScopes: new Set(),
  running: null,
  operations: [],
  opsFilter: "all",
  attentionOnly: false,
  model: null,
  update: null,
  updateDismissedVersion: localStorage.getItem("fow.updateDismissedVersion"),
  appVersion: null,
  parent: null,
  serverSession: null,
  authConfig: null,
  authToken: localStorage.getItem("fow.authToken"),
  devMode: false,
  monitorPanel: "kernels",
  skyDashboard: null,
  invitedRunsByBot: {},
  botsLoaded: false,
  monitorLoaded: false,
  localRepos: null,
  inspectedRepo: null,
  cancelConfirmWorkId: null,
};
const LOCAL_RUN = "local-agent-run-v1",
  CPU = "numpy-attention-v1",
  SIM = "pallas-sim-v2";
const titles = {
  settings: "设置",
  home: "全部任务",
  projects: "项目与任务",
  bots: "Bot 库",
  templates: "模板",
  monitor: "监控中心",
  library: "经验库",
  new: "新建任务",
};
const statuses = {
  exported: "已写入分支",
  draft: "待审合同",
  contract_frozen: "待运行",
  baseline_ready: "基线就绪",
  searching: "已暂停",
  verifying: "待复测",
  paused: "已暂停",
  blocked: "已阻塞",
  cancelled: "已取消",
  waiting_approval: "待确认",
  archived: "已归档",
  no_winner: "未达标",
};
const sources = {
  seed: "初始探索",
  feedback: "邻域搜索",
  experience_candidate: "历史经验",
  external: "外部提案",
};
const kinds = {
  lowering: "离线 TPU lowering",
  pool_unavailable: "共享池不可达",
  regression: "离线回归",
  regression_check: "独立复跑",
  model_call: "模型调用",
  dispatch: "TPU 作业",
  shortlist: "复测入选",
  branch_export: "分支写入",
  environment: "检查环境",
  baseline: "建立基线",
  search_decision: "选择策略",
  measurement: "测量通过",
  failure: "测量失败",
  verification: "重新验证",
  approval: "确认归档",
  interrupted: "执行中断",
  paused: "运行暂停",
  resumed: "恢复运行",
  blocked: "运行阻塞",
  cancelled: "运行取消",
  agent_output: "真实 Agent 输出",
};
const names = {
  tile: "分块行数",
  pack: "连续布局",
  inplace: "原地计算",
  columns: "投影列宽",
  fuse: "分块投影",
  pipeline: "流水级数",
  prefetch: "预取深度",
};
const byId = (id) => ui.works.find((w) => w.work_id === id);
const current = () => byId(ui.id);
const cpu = (w) => w.contract?.execution_profile_id === CPU;
const parent = (w) => w.contract?.workload.parent;
const isLocalRun = (w) => !!w && specOf(w)?.execution_profile_id === LOCAL_RUN;
const localRunPhase = (w) => {
  if (w.status === "draft") return "待审合同";
  if (w.status === "paused") return "已暂停";
  if (w.status === "blocked") return "已阻塞";
  if (w.status === "cancelled") return "已取消";
  if (w.status === "waiting_approval") return "待人工验收";
  if (w.status === "archived") return "已完成 · 已归档";
  if (w.status === "no_winner") return "未通过验收";
  if (ui.running === w.work_id) {
    if (w.status === "contract_frozen") return "环境与仓库预检中";
    if (w.status === "baseline_ready") return "真实 Agent 执行中";
    if (w.status === "verifying") return "验收标准核对中";
    return "运行中";
  }
  if (w.status === "contract_frozen") return "待启动";
  if (w.status === "baseline_ready") return "预检通过 · 待 Agent 执行";
  if (w.status === "verifying") return "待验收核对";
  return statuses[w.status] || w.status;
};
const profile = (w) =>
  isLocalRun(w) ? "本地仓库 · Run" : isProton(w) ? "白区 · 仅 CPU" : isLlo(w)
    ? groupOf(w) === ADAPT
      ? "JAX 兼容"
      : "LLOScope"
    : isFlex(w)
      ? "TPU v6e-1"
      : !w.contract
        ? "未冻结"
        : cpu(w)
          ? "CPU 实测"
          : "Pallas 模拟";
const mode = (w) =>
  isLocalRun(w)
    ? specOf(w)?.workload?.workflow?.name || "本地工作流"
    : isFlex(w)
      ? "Flex · Packed16"
      : cpu(w)
        ? parent(w)
          ? "Attention + 输出投影"
          : "Attention"
        : "Attention · BF16";
const phase = (w) =>
  isLocalRun(w) ? localRunPhase(w) : isProton(w) ? protonPhase(w) : isFlex(w)
    ? { unknown: "待核对", prepared: "待提交", queued: "等待同步" }[ev(w, "dispatch").at(-1)?.state] ||
      (w.status === "searching" ? "待下一轮" : statuses[w.status])
    : ui.running === w.work_id && runnable(w)
      ? "运行中"
      : w.approvals.length && w.status === "waiting_approval"
        ? "待归档"
        : statuses[w.status];
const label = (w) =>
  `<span class="status ${ui.running === w.work_id ? "running" : w.status}">${esc(phase(w))}</span>`;
const evidencePayload = (payload) =>
  payload && typeof payload === "object" ? payload : {};
const ev = (w, k) =>
  w.evidence.filter((e) => e.kind === k).map((e) => evidencePayload(e.payload));
const fmt = (n, places = 3) => (Number.isFinite(n) ? n.toFixed(places) : "—");
const ms = (n) => (n == null ? "—" : `${fmt(n)} ms`);
const pct = (n) => `${Number((100 * n).toFixed(2))}%`;
const change = (base, value) =>
  value == null ? "—" : value > base ? `增加 ${pct(value / base - 1)}` : `降低 ${pct(1 - value / base)}`;
const date = (s) =>
  new Date(s).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
const time = (s) => new Date(s).toLocaleTimeString("zh-CN", { hour12: false });
const tag = (i) => `#${String(i + 1).padStart(2, "0")}`;
const config = (c) =>
  Object.entries(c)
    .map(([k, v]) => `${esc(k)}=${esc(v)}`)
    .join("  ");
const json = (value) => esc(JSON.stringify(value, null, 2));
const link = (id, text) => `<button class="link" data-id="${esc(id)}">${esc(text)}</button>`;
const btn = (action, text, ic = "", cls = "") =>
  `<button class="${cls}" data-action="${action}">${ic ? icon(ic) : ""}${esc(text)}</button>`;
const runnable = (w) =>
  ["contract_frozen", "baseline_ready", "searching", "verifying"].includes(w.status) &&
  [LOCAL_RUN, CPU, SIM, FLEX, LLO, ADAPT].includes(w.contract?.execution_profile_id);
const proposalReady = (w) =>
  w.status === "baseline_ready" || (w.status === "searching" && w.trials.length === w.candidates.length);

function rowsFor(w) {
  const decisions = ev(w, "search_decision"),
    reports = ev(w, "verification");
  return w.candidates.map((c, i) => {
    const match = (item) => item.candidate_id === c.candidate_id;
    const trial = w.trials.find(match),
      decision = decisions.find((d) => d.selected.includes(c.candidate_id));
    const report = reports.find((v) => v.candidateId === c.candidate_id);
    return {
      i,
      c,
      trial,
      report,
      decision,
      round: decision?.generation ?? trial?.generation,
      tag: tag(i),
      won: !!report?.passed,
      ms: trial?.status === "measured" ? trial.result.metrics.latencyMs : null,
      failed: trial?.status === "failed",
    };
  });
}

async function api(path, body) {
  const headers = body === undefined ? {} : { "Content-Type": "application/json" };
  if (ui.authToken) headers.Authorization = `Bearer ${ui.authToken}`;
  const opts = body === undefined ? { headers } : { method: "POST", headers, body: JSON.stringify(body) };
  let response;
  try {
    response = await fetch((ui.devMode ? "/api/dev" : "/api/v2") + path, opts);
  } catch (netErr) {
    throw Object.assign(new Error("无法连接到本机服务，请确认 Frame Our Work 后台服务正在运行。"), {
      status: 0,
      path,
      source: "local_service",
      cause: netErr,
    });
  }
  let data = {};
  try {
    data = await response.json();
  } catch (_) {
    data = {};
  }
  if (!response.ok)
    throw Object.assign(new Error(data.error || response.statusText || `HTTP ${response.status}`), {
      status: response.status,
      path,
      source: data.source || null,
      upstreamStatus: data.upstreamStatus ?? data.upstream_status ?? null,
      devAvailable: data.devAvailable,
      diagnostic: data.diagnostic,
      blockedReason: data.blockedReason,
      reason: data.reason,
      login_mode: data.login_mode,
      server_url: data.server_url,
    });
  return data;
}

function showError(e, ctx = {}) {
  const box = dialog.open ? $("#modal-error") : $("#error");
  if (box) {
    box.hidden = false;
    if (window.fowFeedback?.formatErrorHtml) {
      box.innerHTML = window.fowFeedback.formatErrorHtml(e, ctx);
    } else {
      box.textContent = e.message;
    }
    box.focus();
  }
  if (!ctx.silentToast && window.fowFeedback?.toastError) {
    window.fowFeedback.toastError(e, ctx);
  }
}

function showLoadError(e) {
  const box = $("#content");
  const message = e.message || "本机服务暂时不可用。";
  const errHtml = window.fowFeedback?.formatErrorHtml ? window.fowFeedback.formatErrorHtml(e) : `<p class="sub">${esc(message)}</p>`;
  box.innerHTML = `<section class="page empty load-error" role="alert" tabindex="-1"><h1>无法读取本机任务</h1>${errHtml}<div style="margin-top:14px"><button class="primary" data-action="refresh">重试 ${icon("refresh")}</button></div></section>`;
  $("#error").hidden = true;
  $("#notice").textContent = message;
  box.querySelector('[data-action="refresh"]')?.focus();
}

function isNonBlockingControl(source) {
  if (!source) return false;
  const d = source.dataset || {};
  return Boolean(
    d.view ||
      d.id ||
      d.tab ||
      d.select != null ||
      d.trial != null ||
      d.opsFilter ||
      d.botDomain ||
      d.botMode ||
      d.botSelect ||
      d.projectSelect != null ||
      d.botEdit != null ||
      d.botCapEdit != null ||
      d.botClone != null ||
      d.botInviteRun != null ||
      d.botTab != null ||
      d.avatarPick != null ||
      d.timePreset != null ||
      d.removeSkill != null ||
      d.callableToggle != null ||
      d.callableRemove != null ||
      d.soulMode != null ||
      d.constraintsMode != null ||
      d.kvRemove != null ||
      d.botDiffToggle != null ||
      d.botMonitorStatus != null ||
      d.bmFocus != null ||
      d.bmOpenBot != null ||
      d.bmZoom != null ||
      d.evFilter ||
      d.tplMode ||
      d.tplStage ||
      d.template ||
      d.templateVersion ||
      d.monitorGroup != null ||
      d.monitorPanel != null ||
      d.action === "check-sky-dashboard" ||
      d.action === "open-sky-here" ||
      d.monitorRun != null ||
      d.node ||
      d.fold ||
      d.owner ||
      d.kind ||
      d.source ||
      d.testModel != null ||
      d.zoom != null ||
      [
        "set-theme",
        "close-inspector",
        "toggle-attention",
        "close",
        "fold-all",
        "add-bot-skill",
        "toggle-avatar-popover",
        "close-avatar-popover",
        "save-bot-draft",
        "restore-bot-draft",
        "discard-bot-draft",
        "bot-dry-run",
        "bot-clone-source",
        "add-constraint-kv",
        "open-settings-models",
        "invite-new-task",
        "open-invited-run",
        "toggle-create-project",
        "cancel-create-project",
        "toggle-create-task",
        "cancel-create-task",
      ].includes(d.action),
  );
}

async function action(fn, source = null) {
  if (isNonBlockingControl(source)) {
    try {
      await fn();
    } catch (e) {
      showError(e);
    }
    return;
  }
  const scopeKey = source
    ? source.dataset.action || source.dataset.llo || source.dataset.gateApprove || "scoped-btn"
    : "background";
  if (source?.dataset.scopedBusy === "1" || (scopeKey !== "background" && ui.busyScopes.has(scopeKey))) {
    return;
  }
  ui.busyScopes.add(scopeKey);
  if (source) source.dataset.scopedBusy = "1";
  $("#notice").textContent = "正在处理，请稍候。";
  $("#error").hidden = true;
  if ($("#modal-error")) $("#modal-error").hidden = true;
  const runTask = async () => {
    try {
      await fn();
    } catch (e) {
      if (document.body.classList.contains("sign-in") && $(".login-card .sub")) {
        $(".login-card .sub").textContent = e.message;
        window.fowFeedback?.toastError?.(e);
      } else {
        showError(e);
      }
    } finally {
      ui.busyScopes.delete(scopeKey);
    }
  };
  try {
    if (source && window.fowFeedback?.withButtonSpinner) {
      await window.fowFeedback.withButtonSpinner(source, runTask);
    } else {
      if (source) {
        source.disabled = true;
        source.setAttribute("aria-busy", "true");
      }
      await runTask();
    }
  } finally {
    ui.busyScopes.delete(scopeKey);
    if (source) {
      delete source.dataset.scopedBusy;
      if (!window.fowFeedback?.withButtonSpinner) {
        source.disabled = false;
        source.removeAttribute("aria-busy");
      }
    }
  }
}

function navigate(view, id = null, parentId = null) {
  Object.assign(ui, {
    view,
    zoom: null,
    id,
    node: null,
    editing: null,
    parent: parentId,
    tab: "trace",
    selected: null,
  });
  if (skyPanelActive()) loadSkyDashboard();
  else {
    clearSkyDashboard();
    render();
  }
  window.scrollTo(0, 0);
}

function shell() {
  const w = current();
  $("#crumb").innerHTML =
    ui.view === "detail"
      ? `<button data-view="home">全部任务</button>${icon("right")}<span>${esc(w.title)}</span>`
      : `工作台 ${icon("right")} <span>${titles[ui.view]}</span>`;
  $("#tools").innerHTML =
    ui.view === "detail" && !w.teamRecord
      ? `${w.contract && [LOCAL_RUN, FLEX, LLO, ADAPT].includes(groupOf(w)) ? btn("result", "验收产物", "download", "plain") : ""}${btn("manifest", "导出运行记录", "json", "plain")}<span class="profile ${isLocalRun(w) || cpu(w) || isFlex(w) || isLlo(w) || isProton(w) ? "" : "sim"}">${profileIcon(groupOf(w))}${profile(w)}</span>`
      : "";
  document
    .querySelectorAll(".sidebar [data-view]")
    .forEach(
      (b) =>
        b.classList.toggle(
          "active",
          (b.dataset.view === ui.view ||
            (b.dataset.view === "skypilot" && ui.view === "monitor" && ui.monitorPanel === "skypilot")),
        ),
    );
  $("#recent").innerHTML = ui.works.length
    ? `<h3>最近任务</h3>${ui.works
        .slice(0, 8)
        .map(
          (item) =>
            `<button title="${esc(item.title)}" data-id="${item.work_id}" class="${ui.id === item.work_id ? "active" : ""}"><i class="dot ${item.work_id === ui.running ? "running" : item.status}"></i><span>${esc(item.title)}</span></button>`,
        )
        .join("")}`
    : "";
  $("#local").innerHTML = ui.team
    ? `${icon("team")}<div><b>${esc(ui.team.principal.handle)}</b><small title="${esc(ui.team.error)}">${ui.team.error ? "同步待处理" : "团队在线"} · ${esc(ui.team.principal.team)}</small></div><button class="plain" data-action="signout">退出</button>`
    : ui.devMode
      ? `${icon("monitor")}<div><b>开发工作区</b><small>仅本机 · 不同步</small></div><button class="plain" data-action="retry-team">退出</button>`
      : `${icon("monitor")}<div><b>本地工作区</b><small>${ui.running ? "执行器运行中" : "仅此设备"}${ui.appVersion ? ` · v${esc(ui.appVersion)}` : ""}</small></div>`;
  syncThemeControls();
}

let timer,
  requestId = 0;
function applyOverview(overview) {
  ui.team = overview.team;
  ui.works = overview.recentWorks;
  if (ui.team) {
    document.body.classList.toggle("reader", ui.team.principal.role === "reader");
    const local = new Set(ui.works.map((w) => w.work_id));
    for (const r of ui.team.records)
      if (r.kind === "work" && !local.has(r.id)) {
        ui.works.push({
          work_id: r.id,
          title: r.title,
          status: r.status,
          created_by: r.owner,
          updated_at: r.updated,
          teamRecord: r,
          evidence: [],
          trials: [],
          approvals: [],
          contract: null,
        });
      }
    ui.works.sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  }
  ui.assets = overview.assets;
  ui.operations = overview.operations || [];
  ui.running = overview.runningId;
  if (skyPanelActive() && ui.skyDashboard?.scope !== skyScope()) loadSkyDashboard();
}

async function sync(force = false) {
  clearTimeout(timer);
  const request = ++requestId;
  const prev = ui.running;
  const before = byId(prev)?.version;
  if (prev && !force) {
    const progress = await api(`/works/${prev}/progress`);
    if (request !== requestId) return;
    ui.works = [progress.work, ...ui.works.filter((w) => w.work_id !== prev)];
    ui.running = progress.runningId;
  } else {
    const overview = await api("/overview");
    if (request !== requestId) return;
    applyOverview(overview);
  }
  if (ui.view === "detail" && !current()) ui.view = "home";
  if (force || before !== byId(prev)?.version || prev !== ui.running) {
    if (
      ui.view === "new" ||
      (ui.view === "detail" && ui.id !== prev && !force && prev === ui.running)
    )
      shell();
    else render();
  }
  if (ui.running) timer = setTimeout(poll, 300);
}

async function poll() {
  if (ui.busy) {
    timer = setTimeout(poll, 300);
    return;
  }
  try {
    await sync();
    $("#error").hidden = true;
  } catch (e) {
    showError(e);
    timer = setTimeout(poll, 1500);
  }
}

function renderLogin(session) {
  // Keep the established login terminology stable for source-level checks.
  const loginModeTerm = "\u9489\u9489\u767b\u5f55";
  document.body.classList.add("sign-in");
  const config = ui.authConfig || session;
  if (config.login_mode === "local") {
    const message = session.error || "本地模式无需 Dev 账号，直接进入本机工作区。";
    content.innerHTML = `<section class="login-screen"><div class="login-card"><div class="login-brand"><img src="/icon.svg" alt="" width="44" height="44"><h1>进入本地工作区</h1></div><p class="sub" role="status">${esc(message)}</p><div class="actions"><button class="primary" data-action="local-mode">进入本地模式</button><button class="plain" data-action="retry-team">返回登录</button></div></div></section>`;
    return;
  }
  const message =
    session.diagnostic === "network_unreachable"
      ? "\u65e0\u6cd5\u8fde\u63a5\u56e2\u961f\u670d\u52a1\u5668\uff0c\u8bf7\u68c0\u67e5\u7f51\u7edc\u3001VPN \u6216\u8bc1\u4e66\u540e\u91cd\u8bd5\u3002"
      : session.diagnostic === "dingtalk_unconfigured"
        ? "\u56e2\u961f\u670d\u52a1\u5668\u5df2\u8fde\u63a5\uff0c\u4f46\u7ba1\u7406\u5458\u5c1a\u672a\u5b8c\u6210\u9489\u9489\u914d\u7f6e\uff0c\u8bf7\u8054\u7cfb\u7ba1\u7406\u5458\u3002"
        : session.error ||
          (session.ready
            ? "在系统浏览器中选择企业账号并确认，完成后会自动返回工作台。"
          : "\u8bf7\u5148\u5b8c\u6210\u56e2\u961f\u670d\u52a1\u5668\u914d\u7f6e\u3002");
  const shortcut = session.devAvailable
    ? `<div class="dev-entry"><button data-action="dev-entry">${icon("monitor")}开发快速进入</button><small>独立本地工作区，不同步团队数据</small></div>`
    : "";
  content.innerHTML = `<section class="login-screen"><div class="login-card"><div class="login-brand"><img src="/icon.svg" alt="" width="44" height="44"><h1>\u767b\u5f55 Frame Our Work</h1></div><p class="sub" role="status">${esc(message)}</p><fieldset class="login-mode"><legend>1. 选择工作方式</legend><label class="mode-choice"><input type="radio" name="login-login-mode" value="dingtalk" ${config.login_mode !== "local" ? "checked" : ""}><span><b>团队模式 · ${esc(loginModeTerm)}</b><small>连接团队服务器，读取共享任务和负责人信息。</small></span></label><label class="mode-choice"><input type="radio" name="login-login-mode" value="local" ${config.login_mode === "local" ? "checked" : ""}><span><b>本地模式</b><small>只在此设备保存实验，不连接团队服务器。</small></span></label></fieldset><p class="login-mode-note" role="status"></p><div class="login-team-fields"><label>2. 团队服务器地址<input id="login-server-url" type="url" value="${esc(config.server_url || "")}" required></label><label>CA 证书路径（可选）<input id="login-ca-file" value="${esc(config.ca_file || "")}"></label><small>团队模式需要此地址；本地模式不会使用这些字段。</small></div><div class="actions"><button class="primary" data-action="save-login-config">保存并重检</button><button class="primary login-team-action" data-action="dingtalk-login" ${session.ready ? "" : "disabled"}>开始钉钉登录</button><button class="plain login-team-action" data-action="retry-team">重新检查连接</button></div>${shortcut}</div></section>`;
  syncLoginModeFields();
  if (config.login_mode !== "local") {
    const localEntry = document.createElement("button");
    localEntry.className = "plain";
    localEntry.dataset.action = "local-mode";
    localEntry.textContent = "进入离线本地模式";
    content.querySelector(".login-card .actions")?.append(localEntry);
  }
}

function syncLoginModeFields() {
  const mode = document.querySelector('input[name="login-login-mode"]:checked')?.value || "dingtalk";
  const teamMode = mode !== "local";
  const fields = $(".login-team-fields");
  if (fields) {
    fields.hidden = !teamMode;
    fields.querySelectorAll("input").forEach((input) => {
      input.disabled = !teamMode;
      input.required = teamMode && input.id === "login-server-url";
    });
  }
  document.querySelectorAll(".login-team-action").forEach((el) => {
    el.hidden = !teamMode;
  });
  const note = $(".login-mode-note");
  if (note) note.textContent = teamMode
    ? "团队模式会先检查服务器，再打开钉钉授权。"
    : "本地模式会直接进入本机工作区，不会同步团队数据。";
  const save = $('[data-action="save-login-config"]');
  if (save) save.textContent = teamMode ? "保存并重检团队连接" : "进入本地模式";
}

async function watchTeam() {
  const scope = skyScope();
  try {
    const status = await api("/server/status");
    if (skyPanelActive() && scope === skyScope() && skyScope(status.principal) !== scope) {
      blockSkyDashboard("changed");
      await sync(true);
    } else if (status.cursor !== ui.team?.cursor || status.error !== ui.team?.error) {
      if (
        !ui.busy &&
        !dialog.open &&
        !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)
      ) {
        if (["home", "library"].includes(ui.view) || current()?.teamRecord) await sync(true);
        else if (status.error !== ui.team.error) {
          ui.team.error = status.error;
          shell();
        }
      }
    }
  } catch (e) {
    if (scope === skyScope() && (e.status === 401 || e.status === 403)) {
      blockSkyDashboard(e.status === 401 ? "login" : "forbidden");
      if (e.status === 401) return location.reload();
    }
    $("#notice").textContent = e.message;
  }
  setTimeout(watchTeam, 1000);
}

function captureFocusSelector() {
  const el = document.activeElement;
  if (!el || !content.contains(el)) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  for (const attr of [
    "data-tpl-stage-ver",
    "data-tpl-choice",
    "data-tpl-node",
    "data-select",
    "data-monitor-panel",
    "data-theme-mode",
    "data-action",
    "data-bot-select",
    "name",
  ]) {
    const val = el.getAttribute(attr);
    if (val != null) return `${el.tagName.toLowerCase()}[${attr}="${CSS.escape(val)}"]`;
  }
  return null;
}

function render() {
  const active = document.activeElement?.dataset.action;
  const focusSel = captureFocusSelector();
  const prevInspectorBody = $(".stage-inspector-body");
  const prevInspectorScroll = prevInspectorBody ? prevInspectorBody.scrollTop : null;
  const scope = JSON.stringify([ui.view, ui.id, ui.tab, ui.kind, ui.templateProfile, ui.templateVersion, ui.tplMode]);
  const detailKey = (el) => el.querySelector(":scope > summary")?.textContent;
  const open = new Map([...content.querySelectorAll("details")].map((el) => [detailKey(el), el.open]));
  const sameScope = content.dataset.scope === scope;
  content.dataset.scope = scope;
  const keepSelection = document.activeElement?.dataset.select;
  shell();
  if (ui.view === "new") return createForm();
  if (ui.view === "projects") content.innerHTML = typeof projectsView === "function" ? projectsView() : "";
  else if (ui.view === "bots") content.innerHTML = botsView();
  else if (ui.view === "monitor") content.innerHTML = monitorCenterView();
  else if (ui.view === "detail")
    content.innerHTML = current().teamRecord
      ? teamDetail(current().teamRecord)
      : typeof isCustomWork === "function" && typeof customWorkPanel === "function" && isCustomWork(current())
        ? customWorkPanel(current())
        : isProton(current())
          ? protonPanel(current())
          : current().draft
            ? draftView(current())
            : isLocalRun(current())
              ? localRunDetail(current())
              : isLlo(current())
                ? regressionView(current())
                : isFlex(current())
                  ? flexDetail(current())
                  : detail(current());
  else if (ui.view === "settings") {
    content.innerHTML = modelView();
    const conn = content.querySelector(".connections .heading");
    if (conn && !content.querySelector(".provider-cost-disclosure")) {
      const readyList = (ui.providers || []).filter((p) => p.models?.length);
      const notice = document.createElement("div");
      notice.className = "provider-cost-disclosure";
      notice.innerHTML = `${icon("shield")}<div><strong>本机模型凭据与费用说明</strong><p>本机已检测到 <b>${readyList.length}</b> 个可用模型来源（${readyList.length ? esc(readyList.map((p) => p.label).join("、")) : "暂无"}）。调用 Agent Bot 或模型提案时，仅使用本机来源的 API Key/账号并按对应服务商计费；个人 Key 与本机绑定路径绝不写入团队共享 Bot 版本。</p></div>`;
      conn.insertAdjacentElement("afterend", notice);
    }
  }
  else if (ui.view === "library") content.innerHTML = library();
  else if (ui.view === "templates") content.innerHTML = templateView();
  else content.innerHTML = home();
  fitMap();
  hydrateStageInspector();
  window.fowFeedback?.mountProgressTimers?.(content);
  if (ui.view === "detail" && current() && !current().teamRecord && !isProton(current())) {
    hydrateRunLivePanels(current());
  }
  const nextInspectorBody = $(".stage-inspector-body");
  if (nextInspectorBody && prevInspectorScroll != null && sameScope) {
    nextInspectorBody.scrollTop = prevInspectorScroll;
  }
  if (ui.running || keepSelection != null || sameScope)
    content.querySelectorAll("details").forEach((el) => {
      const key = el.querySelector(":scope > summary")?.textContent;
      if (sameScope && open.has(key)) el.open = open.get(key);
    });
  if (!dialog.open) {
    if (keepSelection != null)
      content.querySelector(`button[data-select="${keepSelection}"]`)?.focus({ preventScroll: true });
    else if (focusSel && sameScope)
      content.querySelector(focusSel)?.focus({ preventScroll: true });
    else if (active)
      content.querySelector(`[data-action="${active}"]`)?.focus({ preventScroll: true });
  }
}

function blockedOf(w) {
  if (!w) return null;
  if (w.status === "blocked") {
    const latest = ev(w, "blocked").at(-1);
    return (
      latest || {
        code: "blocked_unknown",
        phase: "preflight",
        reason: "运行已阻塞，请检查日志详情。",
        detail: "",
        remediation: "排查仓库、分支或本机 Agent 后点击「恢复运行」。",
      }
    );
  }
  const interrupted = ev(w, "interrupted").at(-1);
  if (interrupted && !["archived", "exported", "cancelled"].includes(w.status)) {
    return {
      code: "step_interrupted",
      phase: w.status,
      reason: interrupted.reason || "上一步执行中断",
      detail: interrupted.version != null ? `version=${interrupted.version}` : "",
      remediation: "可以从上一个检查点恢复运行，或取消该任务。",
    };
  }
  return null;
}

function runMetaStrip(w) {
  if (!w || w.teamRecord) return "";
  const c = specOf(w) || {};
  const wl = c.workload || {};
  const ag = wl.agent || c.budget?.models?.initial || c.budget?.models?.defaultRoute || null;
  const wf = wl.workflow || null;
  const criteria = wl.acceptanceCriteria || c.invariants?.acceptanceCriteria || "";
  const repoLabel = wl.repo ? `${wl.repoName || wl.repo}` : "";
  const branchLabel = wl.branch
    ? `${wl.branch}${c.base_revision ? " @ " + c.base_revision.slice(0, 8) : ""}`
    : c.base_revision
      ? c.base_revision.slice(0, 8)
      : "";
  const agentLabel = ag
    ? `${ag.label || ag.id || "Agent"}${ag.model ? " · " + ag.model : "（未配置模型）"}${ag.effort ? " · " + ag.effort : ""}`
    : "";
  return `<dl class="run-meta-strip" data-run-meta="true" aria-label="运行元信息">
    <div class="run-meta-item"><dt>Run ID</dt><dd><code data-run-id="${esc(w.work_id)}">${esc(w.work_id)}</code></dd></div>
    <div class="run-meta-item"><dt>当前阶段</dt><dd data-run-phase="${esc(w.status)}">${esc(phase(w))}</dd></div>
    <div class="run-meta-item"><dt>负责人 (Owner)</dt><dd data-run-owner="${esc(who(w))}">${esc(who(w))}</dd></div>
    ${repoLabel ? `<div class="run-meta-item"><dt>本地仓库</dt><dd title="${esc(wl.repo)}">${esc(repoLabel)}</dd></div>` : ""}
    ${branchLabel ? `<div class="run-meta-item"><dt>分支与提交</dt><dd><code>${esc(branchLabel)}</code></dd></div>` : ""}
    ${agentLabel ? `<div class="run-meta-item"><dt>真实 Agent</dt><dd>${esc(agentLabel)}</dd></div>` : ""}
    ${wf ? `<div class="run-meta-item"><dt>工作流</dt><dd>${esc(wf.name || wf.id)}</dd></div>` : ""}
    ${criteria ? `<div class="run-meta-item run-meta-criteria"><dt>验收标准</dt><dd data-acceptance-criteria="true">${esc(criteria)}</dd></div>` : ""}
  </dl>`;
}

function renderBlockedBanner(w) {
  const blk = blockedOf(w);
  if (!blk) return "";
  const canResume = w.status === "blocked";
  const canCancel = !["archived", "exported", "cancelled"].includes(w.status);
  return `<section class="blocked-reason-banner" role="alert" data-blocked-reason="true" data-blocked-code="${esc(blk.code || "blocked")}">
    <div class="blocked-reason-main">
      ${icon("ban")}
      <div class="blocked-reason-copy">
        <div class="blocked-reason-head">
          <strong>阻塞原因</strong>
          <code class="meta-chip">${esc(blk.code || "blocked")}</code>
          ${blk.phase ? `<span class="meta-chip">阶段：${esc(blk.phase)}</span>` : ""}
        </div>
        <p data-blocked-message="true">${esc(blk.reason || "运行已阻塞")}</p>
        ${blk.detail ? `<div class="blocked-reason-detail">${esc(blk.detail)}</div>` : ""}
        ${blk.remediation ? `<p class="blocked-reason-next">下一步建议：${esc(blk.remediation)}</p>` : ""}
      </div>
    </div>
    <div class="actions">
      ${canResume ? btn("resume", "恢复运行", "play", "primary") : ""}
      ${canCancel ? btn("cancel-run", "取消运行", "ban") : ""}
    </div>
  </section>`;
}

function renderCancelConfirm(w) {
  if (!w || ui.cancelConfirmWorkId !== w.work_id) return "";
  return `<section class="inline-confirm" data-cancel-confirm="true" role="alert">
    <div>
      <strong>确认取消当前运行？</strong>
      <p>取消后将停止执行并保留现有日志与产物，不能再恢复运行。</p>
    </div>
    <label>取消原因（可选）<input id="cancel-run-reason" maxlength="300" placeholder="例如：需要切换分支或调整验收标准"></label>
    <div class="actions">
      <button type="button" data-action="dismiss-cancel-run">返回</button>
      <button type="button" class="primary" data-action="confirm-cancel-run">${icon("ban")}确认取消运行</button>
    </div>
  </section>`;
}

function renderRunLogsPanel(w) {
  if (!w || w.teamRecord) return "";
  const live = ensureRunLiveState(w.work_id);
  const fallbackLines = [
    `[${w.created_at}] RUN ${w.work_id} · ${w.title} (${w.status})`,
    `Owner: ${who(w)}`,
    ...(w.evidence || []).map(
      (e) =>
        `[${e.created_at || ""}] ${String(e.kind || "").toUpperCase()} ${JSON.stringify(e.payload || {}).slice(0, 260)}`,
    ),
  ].join("\n");
  const logContent = live.runLogText || fallbackLines;
  return `<section class="run-logs-panel" id="run-logs-panel" aria-label="运行日志">
    <div class="spread">
      <div>
        <h2>${icon("clock")} 运行日志 (Logs)</h2>
        <small>来自本机 SQLite 不可变证据账本与 run.log 产物，不以 UI 状态伪造执行成功。</small>
      </div>
      <div class="actions">
        <button type="button" class="plain" data-action="poll-events">${icon("refresh")}刷新日志</button>
      </div>
    </div>
    <pre class="run-logs-pre" data-run-logs="true">${esc(logContent)}</pre>
  </section>`;
}

function localRunControls(w) {
  const terminal = ["archived", "exported", "cancelled"].includes(w.status);
  const isRunning = ui.running === w.work_id && runnable(w);
  const parts = [];
  if (isRunning) {
    parts.push(btn("pause", "暂停", "pause"));
    parts.push(btn("cancel-run", "取消运行", "ban"));
  } else if (w.status === "paused" || w.status === "blocked") {
    parts.push(btn("resume", "恢复运行", "play", "primary"));
    parts.push(btn("cancel-run", "取消运行", "ban"));
  } else if (runnable(w)) {
    if (ui.running) {
      parts.push(link(ui.running, "查看运行中的任务"));
    } else {
      const startLabel = w.status === "contract_frozen" ? "开始运行" : "继续运行";
      if (w.status !== "contract_frozen") parts.push(btn("pause", "暂停", "pause"));
      parts.push(btn("step", "单步", "step"));
      parts.push(btn("start", startLabel, "play", "primary"));
    }
    parts.push(btn("cancel-run", "取消运行", "ban"));
  } else if (w.status === "waiting_approval") {
    parts.push(btn("cancel-run", "取消运行", "ban"));
    parts.push(btn("approve-local", "确认结果并归档", "check", "primary"));
  } else if (terminal) {
    parts.push(btn("new", "新建运行", "plus"));
  }
  return parts.join("");
}

function localRunResultSummary(w) {
  const envEv = ev(w, "environment").at(-1);
  const agentEv = ev(w, "agent_output").at(-1);
  const verifyEv = ev(w, "verification").at(-1);
  const cancelEv = ev(w, "cancelled").at(-1);
  const pauseEv = ev(w, "paused").at(-1);
  const approvalEv = ev(w, "approval").at(-1);
  const statusBanner =
    w.status === "cancelled"
      ? `<p class="warning">${icon("ban")} 任务已取消：${esc(cancelEv?.reason || "用户手动取消")}。</p>`
      : w.status === "paused"
        ? `<p class="branchnote" role="status">${icon("pause")} 运行已暂停（断点：${esc(pauseEv?.resumeStatus || "已保存")}）。可点击「恢复运行」继续，或点击「取消运行」。</p>`
        : w.status === "archived"
          ? `<p class="branchnote" role="status">${icon("check")} 结果已由 ${esc(approvalEv?.actor || who(w))} 确认归档。</p>`
          : "";
  const checksHtml = verifyEv?.checks?.length
    ? `<div class="local-checks-list">${verifyEv.checks
        .map(
          (chk) =>
            `<div class="local-check-row"><span>${icon(chk.passed ? "check" : "error")} <b>${esc(chk.name)}</b></span><small>${esc(chk.detail || "")}</small></div>`,
        )
        .join("")}</div>`
    : "";
  const agentHtml = agentEv
    ? `<div class="local-result-card" data-agent-result="true">
        <div class="spread">
          <h2>${icon("bot")} 真实 Agent 执行产出</h2>
          <span class="meta-chip">${esc(agentEv.provider || "—")} · ${esc(agentEv.model || "—")} · ${duration(agentEv.elapsedMs)}</span>
        </div>
        ${checksHtml}
        <pre class="run-logs-pre" style="margin-top:10px">${esc(agentEv.output || "")}</pre>
      </div>`
    : envEv
      ? `<div class="local-result-card">
          <h2>${icon("shield")} 仓库与环境预检已通过</h2>
          <p class="sub">${esc(envEv.repo)} · 分支 <code>${esc(envEv.branch)}</code> @ <code>${esc((envEv.frozenRevision || "").slice(0, 8))}</code> · Agent：${esc(envEv.agent?.label || "")} (${esc(envEv.agent?.model || "")})</p>
        </div>`
      : w.status === "contract_frozen"
        ? `<div class="local-result-card">
            <h2>${icon("play")} 合同已确认冻结，等待启动</h2>
            <p class="sub">点击右上角「开始运行」按工作流依次执行仓库与 Agent 预检、真实 Agent 执行、验收标准核对。</p>
          </div>`
        : "";
  return statusBanner + agentHtml;
}

function localRunDetail(w) {
  const tabs = [
    ["trace", "运行结果与日志", "activity"],
    ["artifacts", "产物与大圆桌", "artifact"],
    ["contract", "任务合同", "contract"],
    ["events", "执行记录", "clock"],
  ];
  const panels = {
    trace: () =>
      localRunResultSummary(w) +
      graph(w) +
      renderRunLogsPanel(w) +
      renderArtifactsBrowser(w, true),
    artifacts: () => renderRoundtablePanel(w) + renderArtifactsBrowser(w),
    contract: () =>
      `<section class="document"><div class="spread"><h2>${icon("contract")} 任务合同</h2><code>${esc(w.contract_digest)}</code></div><pre style="margin-top:12px">${json(w.contract)}</pre></section>`,
    events: () => events(w, []),
  };
  return `<section class="page detail" data-local-run-detail="true">
    <div class="heading">
      <div>
        <div class="title"><h1>${esc(w.title)}</h1>${label(w)}</div>
        <p class="objective">${esc(w.objective)}</p>
      </div>
      <div class="actions">${localRunControls(w)}</div>
    </div>
    ${runMetaStrip(w)}
    ${renderCancelConfirm(w)}
    ${renderBlockedBanner(w)}
    ${renderHumanGateBar(w)}
    <nav class="tabs" role="tablist" aria-label="运行详情">${tabs
      .map(
        ([key, text, ic]) =>
          `<button role="tab" id="tab-${key}" aria-selected="${ui.tab === key}" aria-controls="panel-${key}" tabindex="${ui.tab === key ? 0 : -1}" class="${ui.tab === key ? "active" : ""}" data-tab="${key}">${icon(ic)}${text}</button>`,
      )
      .join("")}</nav>
    <div id="panel-${ui.tab}" role="tabpanel" aria-labelledby="tab-${ui.tab}">
    ${(panels[ui.tab] || panels.trace)()}</div>
  </section>`;
}

function controls(w) {
  if (ui.running === w.work_id && runnable(w))
    return `${btn("pause", "暂停", "pause")}${btn("cancel-run", "取消运行", "ban")}`;
  if (runnable(w)) {
    if (ui.running) return link(ui.running, "查看运行中的任务");
    const start =
      w.status === "contract_frozen"
        ? "开始运行"
        : w.status === "baseline_ready"
          ? "开始搜索"
          : "继续运行";
    return `${proposalReady(w) ? btn("propose", "模型提案", "bolt") : ""}${btn("step", "单步", "step")}${btn("start", start, "play", "primary")}${btn("cancel-run", "取消运行", "ban")}`;
  }
  if (w.status === "waiting_approval")
    return w.approvals.length
      ? btn("archive", "归档配置", "archive", "primary")
      : btn("confirm", `确认结果 ${rowsFor(w).find((r) => r.won)?.tag}`, "check", "primary");
  if (w.status === "archived" && cpu(w) && !parent(w))
    return btn("inherit", "优化输出投影", "fork", "primary");
  return btn("new", "新建对照任务", "plus");
}

function nextText(w, rows) {
  if (w.draft || w.status === "draft") return "下一步：审阅合同并确认冻结，冻结前不会执行任务。";
  const remaining = rows.filter((r) => !r.trial);
  if (w.status === "contract_frozen")
    return cpu(w) ? "下一步：校验 FP64 参考输出，测量 5 次基线。" : "下一步：检查模拟环境并生成基线。";
  if (proposalReady(w) && ui.running === w.work_id) {
    const route = w.contract.budget.models?.[w.search_generation ? "feedback" : "initial"];
    if (route) return `正在请求 ${route.model}，等待第 ${w.search_generation + 1} 轮提案。`;
  }
  if (proposalReady(w)) return `下一步：选择第 ${w.search_generation + 1} 轮配置。可以加入模型提案。`;
  if (remaining.length) return `下一步：测量 ${remaining[0].tag}，本轮剩余 ${remaining.length} 组。`;
  if (w.status === "verifying")
    return `按初测延迟由低到高复测。已检查 ${ev(w, "verification").length} 组。`;
  if (w.status === "no_winner") return "没有候选通过全部复测条件。查看复测报告了解原因。";
  if (w.status === "archived")
    return `已归档 ${rows.find((r) => r.won)?.tag}。相同负载下将优先尝试该配置。`;
  return w.approvals.length
    ? `已确认 ${rows.find((r) => r.won)?.tag}，归档后可在相同负载下复用。`
    : `入选的是 ${rows.find((r) => r.won)?.tag}。确认前请核对这组参数和复测结果。`;
}

function runAttention(w) {
  const operation = (ui.operations || []).find((item) => item.workId === w.work_id);
  if (held(w)) {
    return {
      tone: "blocked",
      title: "运行被阻塞",
      reason: operation?.reason || "共享 SkyPilot 池不可达，作业尚未提交。",
      action: "检查 SkyPilot 连接",
      view: "skypilot",
    };
  }
  if (w.status === "waiting_approval") {
    return {
      tone: "waiting",
      title: "等待人工确认",
      reason: "结果已完成，确认入选配置后才能归档或写入实验分支。",
      action: w.approvals.length ? "归档配置" : "确认结果",
      actionName: w.approvals.length ? "archive" : "confirm",
    };
  }
  if (w.status === "no_winner") {
    return {
      tone: "blocked",
      title: "本轮未达标",
      reason: "没有候选通过全部复测条件，任务不会自动写入实验分支。",
      action: "查看复测报告",
      tab: "report",
    };
  }
  return operation?.severity === "critical"
    ? { tone: "blocked", title: "需要处理的运行问题", reason: operation.reason, action: operation.nextAction }
    : null;
}

function renderRunContext(w) {
  const attention = runAttention(w);
  const action = attention?.view
    ? `<button type="button" data-view="${attention.view}">${icon("right")}${esc(attention.action)}</button>`
    : attention?.tab
      ? `<button type="button" data-tab="${attention.tab}">${icon("right")}${esc(attention.action)}</button>`
      : attention?.actionName
        ? `<button type="button" data-action="${attention.actionName}">${icon("right")}${esc(attention.action)}</button>`
      : "";
  const statusText = phase(w) || statuses[w.status] || "未知状态";
  return `<section class="run-context ${attention ? `is-${attention.tone}` : ""}" aria-label="任务上下文"><div class="run-context-main"><span class="run-context-item"><b>负责人</b>${esc(who(w))}</span><span class="run-context-item"><b>当前状态</b>${esc(statusText)}</span><span class="run-context-item"><b>${attention ? attention.title : "下一步"}</b>${esc(attention?.reason || nextText(w, rowsFor(w)))}</span></div>${action ? `<div class="actions">${action}</div>` : ""}</section>`;
}

function selectedRow(rows) {
  return (
    rows[ui.selected] ||
    rows.find((r) => r.won) ||
    rows.filter((r) => r.trial).at(-1) ||
    rows[0]
  );
}

function detail(w) {
  if (!w.contract)
    return `<section class="page"><h1>${esc(w.title)}</h1><p>旧版草稿未保存执行规则，请重新选择模板。</p>${btn("new", "新建任务", "plus")}</section>`;
  const rows = rowsFor(w),
    base = ev(w, "baseline")[0]?.latencyMs;
  const chosen = selectedRow(rows);
  const last = w.evidence.at(-1);
  const activeModel =
    proposalReady(w) &&
    ui.running === w.work_id &&
    w.contract.budget.models?.[w.search_generation ? "feedback" : "initial"];
  const stageSource = parent(w);
  const tabs = [
    ["trace", "Bot 拓扑与实验", "fork"],
    ["artifacts", `产物与记录${ensureRunLiveState(w.work_id).artifacts ? ` · ${ensureRunLiveState(w.work_id).artifacts.length}` : ""}`, "artifact"],
    ["report", "复测报告", "shield"],
    ["contract", "任务合同", "contract"],
    ["events", "执行记录", "clock"],
  ];
  const panels = {
    trace: () =>
      graph(w) +
      renderRoundtablePanel(w) +
      trace(w, rows, chosen, base) +
      (rows.length
        ? `<details class="expand"><summary>${icon("fork")} 候选分支 · ${rows.length}</summary>${tree(w, rows, chosen, base)}</details>`
        : "") +
      renderArtifactsBrowser(w, true) +
      usagePanel(w),
    artifacts: () => renderRoundtablePanel(w) + renderArtifactsBrowser(w),
    report: () => report(w, rows) + renderArtifactsBrowser(w, true) + assetLinks(w),
    contract: () => contract(w),
    events: () => events(w, rows),
  };
  return `<section class="page detail">
    <div class="heading"><div><div class="title"><h1>${esc(w.title)}</h1>${label(w)}</div><p class="objective">${esc(w.objective)}</p></div><div class="actions">${controls(w)}</div></div>
    ${runMetaStrip(w)}
    ${renderBlockedBanner(w)}
    ${renderHumanGateBar(w)}
    ${renderRunContext(w)}
    ${stageSource ? `<div class="draft-strip">${icon("fork")}继承自 ${link(stageSource.workId, byId(stageSource.workId)?.title || "上阶段")} <code>${config(stageSource.config)}</code></div>` : ""}
    ${activeModel ? `<p class="branchnote" role="status">${icon("bolt")}${esc(nextText(w, rows))}</p>` : ""}
    <nav class="tabs" role="tablist" aria-label="任务详情">${tabs
      .map(
        ([key, text, ic]) =>
          `<button role="tab" id="tab-${key}" aria-selected="${ui.tab === key}" aria-controls="panel-${key}" tabindex="${ui.tab === key ? 0 : -1}" class="${ui.tab === key ? "active" : ""}" data-tab="${key}">${icon(ic)}${text}</button>`,
      )
      .join("")}<small>${w.trials.length} / ${w.max_trials} 次试验</small></nav>
    <div id="panel-${ui.tab}" role="tabpanel" aria-labelledby="tab-${ui.tab}">
    ${panels[ui.tab]()}</div></section>`;
}

function trace(w, rows, chosen, base) {
  const target = base * w.contract.target_ratio;
  const best = rows.filter((r) => r.ms != null).sort((a, b) => a.ms - b.ms)[0];
  const pinned = rows.find((r) => r.won);
  if (!rows.length)
    return `<div class="before"><section><h2>${base ? "基线已就绪" : "准备测量基线"}</h2><p>${esc(nextText(w, rows))}</p><dl class="facts"><dt>负载</dt><dd>${mode(w)} · ${w.contract.workload.shape.join(" × ")}</dd><dt>基线</dt><dd>${base ? ms(base) : "尚未测量"}</dd><dt>验收目标</dt><dd>${base ? `≤ ${ms(target)} · ` : ""}延迟降低至少 ${pct(1 - w.contract.target_ratio)}</dd><dt>试验预算</dt><dd>${w.max_trials} 次</dd></dl></section><section><h2>如何运行</h2><p>「单步」只推进一次基线、策略选择、测量或复测。每一步都会保存。</p><p>自动运行时可随时暂停。想用自己的模型，在建立基线后选择「模型提案」。</p>${btn("contract", "查看验收规则", "file", "plain")}</section></div>`;
  return `<div class="trace"><section class="history">
    <div class="trend"><div class="chart-title"><h2>${icon("chart")} 初测延迟 <small>ms</small></h2><span class="key"><i></i>单次试验<i></i>历史最低<i></i>目标</span></div>
    <div class="chart-values">基线 <b>${fmt(base)}</b> 目标 ≤ <b>${fmt(target)}</b> 最低 <b class="accent">${fmt(best?.ms)}</b>${best ? `<span class="${best.ms < base ? "good" : ""}">${change(base, best.ms)}</span>` : ""}</div>
    ${latencyChart(rows, base, target, chosen)}</div>
    <div class="table-title"><h2>试验记录</h2><small>${pinned ? `复测通过 ${pinned.tag}` : `第 ${w.search_generation} 轮`}</small></div>
    <div class="trial-list"><div class="trial header-row"><span>试验</span><span>来源</span>${paramKeys(
      w,
    )
      .map((k) => `<span>${k}</span>`)
      .join("")}<span>延迟 / ms</span><span>结果</span></div>
    ${rows
      .map(
        (r) =>
          `<button class="trial ${r === chosen ? "picked" : ""}" data-select="${r.i}" aria-pressed="${r === chosen}"><span>${r.tag}</span><span>R${r.round} · ${sources[r.c.kind] || "提案"}</span>${paramKeys(
            w,
          )
            .map((k) => `<span>${r.c.payload.config[k] ?? "—"}</span>`)
            .join(
              "",
            )}<strong>${fmt(r.ms)}${r.ms ? `<small class="speed">${fmt(base / r.ms, 3)}×</small>` : ""}</strong><span class="${r.failed ? "bad" : r.won ? "good" : r.ms != null ? "neutral" : ""}">${r.failed ? "失败" : r.won ? "复测达标" : r.ms != null ? (r.report ? "复测未过" : "初测通过") : "待测"}</span></button>`,
      )
      .join("")}</div>
  </section>${inspector(w, rows, chosen, base)}</div>`;
}

function paramKeys(w) {
  return !cpu(w)
    ? ["tile", "pipeline", "prefetch"]
    : parent(w)
      ? ["columns", "fuse", "pack"]
      : ["tile", "pack", "inplace"];
}

function reason(r) {
  const text = r.trial?.failure_reason;
  return (
    {
      "simulated memory budget exceeded": "模拟内存超限，编译失败。",
      "simulated numerical tolerance failure": "模拟数值误差超出容差。",
    }[text] ||
    text ||
    "未通过检查。"
  );
}

function tree(w, rows, chosen, base) {
  if (!rows.length) return '<div class="empty">还没有候选。建立基线后，单步生成第一轮配置。</div>';
  const groups = ev(w, "search_decision").map((d) => {
    const set = rows.filter((r) => d.selected.includes(r.c.candidate_id));
    const anchor = rows.find((r) => r.c.candidate_id === d.anchorId);
    const excluded = d.rejected.filter((item) => item.reason === "duplicate").length;
    const branches = set
      .map((r) => {
        const edits = Object.entries(r.c.payload.changes || {});
        const diff = edits.length
          ? edits.map(([key, [from, to]]) => `${esc(key)} ${from} → ${to}`).join(" · ")
          : config(r.c.payload.config);
        return `<button class="branch ${r === chosen ? "picked" : ""}" data-select="${r.i}" aria-pressed="${r === chosen}"><b>${r.tag}</b><span>${r.c.kind !== "feedback" ? `<small>${sources[r.c.kind] || "提案"}</small>` : ""}<code>${diff}</code></span><strong class="${r.failed ? "bad" : r.won ? "good" : ""}">${r.failed ? "未通过" : r.ms == null ? "待测" : ms(r.ms)}</strong></button>`;
      })
      .join("");
    const height = 56 * set.length;
    const strokes = set
      .map((r, i) => {
        const end = 28 + 56 * i;
        if (anchor && !r.c.payload.parentCandidateId) return "";
        return `<path class="${r === chosen ? "selected" : ""}" d="M0 ${height / 2}C24 ${height / 2} 16 ${end} 40 ${end}"/>`;
      })
      .join("");
    return `<section class="generation"><div class="spread"><h2>第 ${d.generation} 轮 · ${anchor ? "局部调整" : d.generation === 1 ? "多起点探索" : "重新探索"}</h2><small>${excluded ? "去重 " + excluded + " 组 · " : ""}剩余 ${d.budgetAfter} 次</small></div>
      <p>${esc(d.rationale)}</p><div class="branches"><div class="origin">${anchor ? `<button class="ancestor" data-select="${anchor.i}">${icon("fork")} ${anchor.tag}<small>${ms(anchor.ms)}</small></button>` : `${icon("stack")} ${d.generation === 1 ? "初始配置" : "保守配置"}`}</div><svg viewBox="0 0 40 ${height}" preserveAspectRatio="none" aria-hidden="true">${strokes}</svg><div>${branches}</div></div></section>`;
  });
  return `<div class="history">${groups.join("")}</div>`;
}

function inspector(w, rows, r, base) {
  const { trial, c, decision } = r,
    m = trial?.result.metrics,
    payload = c.payload;
  const parentRow = rows.find((row) => row.c.candidate_id === payload.parentCandidateId);
  const v = r.report;
  return `<aside class="inspector">
    <div class="inspect-title"><h2>试验 ${r.tag}</h2><small>第 ${r.round} 轮</small></div>
    <div class="inspect-result ${r.failed ? "bad" : ""}">${r.failed ? "检查失败" : r.ms == null ? "等待测量" : ms(r.ms)}</div>
    ${r.ms != null ? `<p class="${r.ms < base ? "good" : ""}">比初始基线${change(base, r.ms)}</p>` : r.failed ? `<p class="bad">${esc(reason(r))}</p>` : ""}
    <h3>为什么选它</h3>
    <div class="lineage">${icon("fork")}${parentRow ? `<button class="link" data-select="${parentRow.i}">${parentRow.tag}</button>${icon("arrow")}` : ""}${r.tag} · ${sources[c.kind] || "提案"}</div>
    <p>${c.kind === "external" ? "由外部提案指定。配置范围和合同摘要已校验。" : payload.sourceWorkId ? `来自 ${link(payload.sourceWorkId, "已归档配置")}，本次独立计时。` : c.kind === "seed" ? "用不同的起始配置比较性能，确定下一轮搜索起点。" : esc(decision?.rationale)}</p>
    <dl class="params">${paramKeys(w)
      .map(
        (k) =>
          `<dt>${names[k]} <code>${k}</code></dt><dd>${payload.changes?.[k] ? `<s>${payload.changes[k][0]}</s>${icon("arrow")}` : ""}<b>${payload.config[k] ?? "—"}</b></dd>`,
      )
      .join("")}</dl>
    ${m ? `<h3>检查结果</h3><dl class="params">${cpu(w) ? `<dt>最大绝对误差</dt><dd>${m.maxAbsError?.toExponential(2) ?? "—"}</dd><dt>计时样本</dt><dd>${m.samplesMs?.length ?? 0} 次</dd>` : `<dt>模拟编译</dt><dd>${m.compile === "pass" ? "通过" : "失败"}</dd><dt>模拟内存</dt><dd>${m.memoryMb ?? "—"} MB</dd>`}<dt>数值检查</dt><dd>${m.correctness === "pass" ? "通过" : m.correctness === "fail" ? "失败" : "未执行"}</dd></dl>` : ""}
    ${v ? `<button class="verify ${v.passed ? "passed" : ""}" data-tab="report">${icon("shield")}复测${v.passed ? "达标" : "未通过"} · ${ms(v.receipt.metrics.latencyMs)}${icon("right")}</button>` : ""}
    ${trial ? btn("receipt", "查看原始记录", "json", "link") : ""}
    <p class="next">${esc(nextText(w, rows))}</p>
  </aside>`;
}

function contract(w) {
  const c = w.contract,
    spec = c.workload,
    b = ev(w, "baseline")[0];
  return `<section class="document"><h2>${icon("contract")} 任务合同</h2><dl class="facts">
    <dt>负载</dt><dd>${mode(w)} · ${spec.shape.join(" × ")} · ${esc(spec.dtype)}</dd>
    <dt>执行环境</dt><dd>${profile(w)} · ${esc(c.execution_profile_id)} ${cpu(w) ? ` · NumPy ${esc(spec.numpy)}` : ""}</dd>
    <dt>可调整</dt><dd>${paramKeys(w)
      .map((k) => `${names[k]} (${k})`)
      .join("、")}</dd>
    <dt>验收规则</dt><dd>${cpu(w) ? "FP64 参考校验通过，配对加速超过噪声门槛，" : "模拟编译与数值检查通过，"}复测延迟降低至少 ${pct(1 - c.target_ratio)}。</dd>
    <dt>初始基线</dt><dd>${ms(b?.latencyMs)}${b?.samplesMs ? ` · 样本 ${b.samplesMs.map((x) => fmt(x)).join(" / ")}` : ""}</dd>
    <dt>预算</dt><dd>${w.max_trials} 次，串行执行。基线和复测另计。</dd>
    <dt>合同摘要</dt><dd><code>${w.contract_digest}</code></dd></dl>
    <details><summary>${icon("json")} 完整合同</summary><pre>${json(c)}</pre></details></section>`;
}

function report(w, rows) {
  const reports = ev(w, "verification");
  const v = w.verification;
  return `<section class="document"><h2>${icon("shield")} ${v ? "复测通过" : w.status === "no_winner" ? "未达标" : "复测报告"}</h2><p>${nextText(w, rows)}</p>
    ${cpu(w) ? "<p>换用新输入，交替测量基线与候选各 7 次，取中位数。延迟要达到目标，加速幅度还要超过配对噪声门槛。</p>" : "<p>仅用模拟器重算，不代表设备实测。</p>"}
    ${reports
      .map((item) => {
        const r = rows.find((r) => r.c.candidate_id === item.candidateId),
          m = item.receipt.metrics,
          g = item.gate;
        const verdict = item.passed
          ? "通过"
          : item.checksPassed === false
            ? "记录或数值校验失败"
            : m.latencyMs > item.targetMs
              ? "降幅不足"
              : "未超过噪声";
        return `<article class="verification"><div class="spread"><button class="link" data-select="${r.i}">试验 ${r.tag} ${icon("right")}</button><b class="${item.passed ? "good" : "bad"}">${verdict}</b></div>
      <p>复测基线 ${ms(item.baseline.latencyMs)}　目标 ≤ ${ms(item.targetMs)}　候选 <b>${ms(m.latencyMs)}</b>　${change(item.baseline.latencyMs, m.latencyMs)}</p>
      ${g?.pairs ? `<p>加速幅度 ${pct(g.speedGain)} · 噪声门槛 ${pct(g.noiseMargin)}</p><details><summary>查看 7 对样本</summary><table><thead><tr><th>计时 / ms</th>${m.samplesMs.map((_, j) => `<th>${j + 1}</th>`).join("")}</tr></thead><tbody>${[item.baseline, m].map((b, i) => `<tr><th>${i ? "候选" : "基线"}</th>${b.samplesMs.map((x) => `<td>${fmt(x)}</td>`).join("")}</tr>`).join("")}</tbody></table></details>` : ""}</article>`;
      })
      .join("")}
    ${w.approvals.length ? `<p>本机确认 · ${date(w.approvals[0].created_at)} · ${w.status === "archived" ? "已归档" : "等待归档"}。没有修改仓库。</p>` : ""}</section>`;
}

function events(w, rows) {
  return `<section class="document"><h2>${icon("clock")} 执行记录</h2><p>按提交顺序排列。展开查看输入、决策和测量原文。</p>${w.evidence
    .map((e) => {
      const r = rows.find((r) => r.trial?.trial_id === e.trial_id);
      const p = evidencePayload(e.payload);
      let note = r?.tag || "";
      if (e.kind === "search_decision")
        note = `第 ${p.generation} 轮 · ${p.selected.length} 组，剩余 ${p.budgetAfter} 次。${p.rationale}`;
      if (e.kind === "failure" && r) note += ` · ${reason(r)}`;
      if (e.kind === "measurement") note += ` · ${ms(p.metrics.latencyMs)}`;
      if (e.kind.startsWith("regression")) note = `${p.success}/${p.total} · ${duration(p.elapsedMs)}`;
      if (e.kind === "verification") note += p.passed ? " · 达标" : " · 未通过";
      if (e.kind === "interrupted") note = p.reason;
      if (e.kind === "model_call")
        note = `R${p.round} · ${p.model} · ${duration(p.elapsedMs)} · ${p.status}`;
      if (e.kind === "dispatch") note = `${p.name} · ${p.state} ${p.job ? "#" + p.job : ""}`;
      return `<details><summary><time>${time(e.created_at)}</time> <b>${kinds[e.kind] || esc(e.kind)}</b> ${esc(note)}</summary><pre>${json(e)}</pre></details>`;
    })
    .join("")}</section>`;
}

function modal(title, body, actions = "") {
  // Yield #dialog-title from any docked stage inspector so IDs remain unique.
  const dockedTitle = $(".stage-inspector-head #dialog-title");
  if (dockedTitle) dockedTitle.removeAttribute("id");
  dialog.innerHTML = `<div class="spread"><h2 id="dialog-title">${esc(title)}</h2><button data-action="close" class="icon-button" aria-label="关闭">${icon("close")}</button></div>${body}<p id="modal-error" role="alert" tabindex="-1" hidden></p><div class="actions">${actions}</div>`;
  dialog.showModal();
}

dialog.addEventListener("close", () => {
  const dockedTitle = $(".stage-inspector-head h2");
  if (dockedTitle) dockedTitle.id = "dialog-title";
});

async function copy(selector, button) {
  const el = $(selector);
  try {
    await navigator.clipboard.writeText(el.value ?? el.textContent);
  } catch {
    el.focus();
    el.select();
    if (!document.execCommand("copy")) throw new Error("请按 Ctrl+C 复制选中内容。");
  }
  button.textContent = "已复制";
}

async function command(name, body = {}) {
  const path = `/works/${ui.id}/${name}`;
  try {
    await api(path, body);
  } catch (e) {
    await sync(true);
    throw e;
  }
  if (dialog.open) dialog.close();
  if (name !== "pause") {
    ui.selected = null;
    ui.node = null;
  }
  if (["step", "start"].includes(name)) ui.tab = "trace";
  await sync(true);
  $("#notice").textContent = phase(current());
}

async function saveAuthConfig(prefix) {
  const mode = document.querySelector(`input[name="${prefix}-login-mode"]:checked`)?.value || "dingtalk";
  const url = $(`#${prefix}-server-url`)?.value.trim();
  const ca = $(`#${prefix}-ca-file`)?.value.trim() || null;
  ui.authConfig = await api("/server/config", { login_mode: mode, server_url: url, ca_file: ca });
  ui.serverSession = null;
  window.fowFeedback?.toast({ variant: "ok", message: "已保存服务器配置，正在重检连通性。" });
  return startWorkspace();
}

async function handle(el) {
  const { view, id, action: name, tab, select } = el.dataset,
    w = current();
  switch (name) {
    case "install-update": {
      const update = ui.update;
      if (!update?.available) return;
      const size = Number(update.sizeBytes || 0).toLocaleString();
      const confirmed = window.confirm(
        `发现 Frame Our Work v${update.version}。\n下载：${update.assetName || "Windows Setup"}\n大小：${size} bytes\nSHA-256：${update.sha256}\n\n确认下载并校验后启动安装吗？`,
      );
      if (!confirmed) return;
      if (!window.pywebview?.api?.install_update) throw new Error("应用内更新仅支持 Windows Desktop");
      await window.pywebview.api.install_update(update);
      window.fowFeedback?.toast({ variant: "ok", message: "更新已校验并开始安装，应用即将重启。" });
      return;
    }
    case "dismiss-update": {
      const version = ui.update?.version;
      if (version) {
        ui.updateDismissedVersion = version;
        localStorage.setItem("fow.updateDismissedVersion", version);
      }
      render();
      return;
    }
    case "set-theme": {
      const mode = el.dataset.themeMode === "dark" ? "dark" : "light";
      await setThemeMode(mode);
      return;
    }
    case "dev-entry":
      ui.devMode = true;
      return startWorkspace();
    case "local-mode":
      await api("/server/config", {
        login_mode: "local",
        server_url: ui.authConfig?.server_url || "https://fow.frame.infiscale.cn",
        ca_file: null,
      });
      ui.authToken = null;
      localStorage.removeItem("fow.authToken");
      return startWorkspace();
    case "retry-team":
      return startWorkspace();
    case "save-login-config":
      return saveAuthConfig("login");
    case "dingtalk-login": {
      await api("/server/login", {});
      $(".login-card .sub").textContent = "请在浏览器中确认钉钉授权。";
      const until = Date.now() + 300000;
      while (Date.now() < until) {
        await new Promise((resolve) => setTimeout(resolve, 1400));
        if ((await api("/server/finish", {})).authenticated) return location.reload();
      }
      throw new Error("授权已超时，请重新登录。");
    }
  }
  if (el.dataset.share) {
    const asset = latestAssets().find((x) => x.id === el.dataset.share);
    ui.sharing = { id: asset.id, version: asset.version };
    return modal(
      "分享给本组成员",
      `<p>${esc(asset.module)} · ${esc(asset.title)} v${asset.version}</p><pre>${esc(asset.text)}</pre><small>分享后团队成员可阅读正文，后续修订需重新分享。</small>`,
      btn("close", "取消") + btn("share-confirm", "确认分享", "check", "primary"),
    );
  }
  // Authenticated artifact content download (GET /runs/{runId}/artifacts/{artifactId}/content)
  if (el.dataset.artifactDownload && typeof window.downloadRunArtifact === "function") {
    const wid = el.dataset.workId || w?.work_id;
    if (wid) {
      await window.downloadRunArtifact(wid, el.dataset.artifactDownload, {
        name: el.dataset.artifactName || undefined,
        contentType: el.dataset.artifactType || undefined,
      });
    }
    return;
  }
  // Let upgraded Bot Library invite, modal & cognitive review handlers run before workspace.js fallback
  if (
    typeof handleBotLibraryAction === "function" &&
    (el.dataset.botInviteRun != null ||
      [
        "confirm-bot-invite",
        "retry-bot-invite",
        "invite-new-task",
        "open-invited-run",
        "open-settings-models",
        "submit-cognitive-review",
        "approve-cognitive-review",
        "revoke-cognitive-review",
        "refresh-cognitive-reviews",
      ].includes(el.dataset.action))
  ) {
    if (await handleBotLibraryAction(el)) return;
  }
  if (typeof handleProjectsAction === "function" && (await handleProjectsAction(el))) return;
  if (await workspaceAction(el, w)) return;
  if (typeof handleBotMonitorAction === "function" && (await handleBotMonitorAction(el))) return;
  if (typeof handleBotLibraryAction === "function" && (await handleBotLibraryAction(el))) return;
  if (view) {
    if (view === "skypilot") {
      ui.monitorPanel = "skypilot";
      return navigate("monitor");
    }
    if (view === "settings") ui.providers = (await api("/models")).providers;
    if (view === "projects" && typeof loadProjectsData === "function") {
      const teamReady = Boolean(!ui.devMode && ui.team?.principal);
      if (teamReady && window.fowFeedback?.runWithSkeleton && !ui.projectsState?.loaded) {
        await window.fowFeedback.runWithSkeleton({
          container: content,
          kind: "cards",
          count: 4,
          hasExistingData: Boolean(ui.projectsState?.loaded && ui.projectsState?.projects?.length),
          load: () => loadProjectsData({ silentRender: true }).catch(() => {}),
          renderReal: () => navigate(view),
          revealSelector: ".pt-project-card, .pt-task-card",
        });
        return;
      }
      if (teamReady) await loadProjectsData({ silentRender: true }).catch(() => {});
    }
    if (view === "bots") {
      if (window.fowFeedback?.runWithSkeleton && !ui.botsLoaded) {
        await window.fowFeedback.runWithSkeleton({
          container: content,
          kind: "bots",
          count: 4,
          hasExistingData: Boolean(ui.botsLoaded && ui.bots?.length),
          load: () => loadBotsData().catch(() => {}),
          renderReal: () => navigate(view),
          revealSelector: ".bots-list .bot-card",
        });
        return;
      }
      await loadBotsData().catch(() => {});
    }
    if (view === "monitor" && ui.monitorPanel !== "skypilot") {
      if (window.fowFeedback?.runWithSkeleton && !ui.monitorLoaded) {
        await window.fowFeedback.runWithSkeleton({
          container: content,
          kind: ui.monitorPanel === "bots" ? "bots" : "table",
          count: 4,
          hasExistingData: Boolean(ui.monitorLoaded),
          load: () => Promise.all([loadMonitorData().catch(() => {}), loadBotsData().catch(() => {})]),
          renderReal: () => navigate(view),
          revealSelector: ".compare-table tbody tr, .bm-bot-card",
        });
        return;
      }
      await Promise.all([loadMonitorData().catch(() => {}), loadBotsData().catch(() => {})]);
    }
    if (view === "templates" && !ui.bots?.length) await loadBotsData().catch(() => {});
    navigate(view);
    if (ui.team && ["home", "library"].includes(view)) await sync(true);
    return;
  }
  if (el.dataset.trial != null) {
    ui.selected = el.dataset.trial === "verify" ? null : Number(el.dataset.trial);
    return render();
  }
  if (id) return navigate("detail", id);
  if (tab || select != null) {
    ui.tab = tab || "trace";
    if (select != null) ui.selected = Number(select);
    render();
    if (select != null) {
      const target = $(
        el.matches(".branch, .ancestor")
          ? ".branch.picked"
          : el.matches(".hit")
            ? ".hit[aria-pressed=true]"
            : ".trial.picked",
      );
      target?.focus({ preventScroll: true });
      if (matchMedia("(max-width: 1000px)").matches)
        $(".inspector").scrollIntoView({ block: "nearest" });
    } else $(`.tabs [data-tab=${tab}]`)?.focus({ preventScroll: true });
    return;
  }
  switch (name) {
    case "replay":
      el.textContent = "校验 XPlane…";
      try {
        ui.replay = await api("/flex/history");
        return render();
      } finally {
        el.textContent = "读取原件";
      }
    case "check-sky":
      el.textContent = "连接中…";
      try {
        const result = await api("/flex/probe", {});
        skyDiagnosis(result);
      } finally {
        el.textContent = "检查连接";
      }
      return;
    case "prepare":
      el.textContent =
        !$("#heads")?.value &&
        w.status !== "verifying" &&
        w.contract.budget.models?.[w.search_generation ? "feedback" : "initial"]
          ? "请求模型中…"
          : "准备中…";
      return command("prepare", { version: w.version, heads: Number($("#heads")?.value) || null });
    case "repack":
      return command("repack", { version: w.version });
    case "confirm-sky":
      return modal(
        "提交到 shared-v6e？",
        `<p>将发送冻结版本的源码、基准和候选到远端。占用一台 TPU v6e-1，会产生计算费用。</p><code>${esc(ev(w, "dispatch").at(-1).name)}</code>`,
        btn("close", "取消") + btn("sky-submit", "确认提交", "bolt", "primary"),
      );
    case "sky-submit":
      el.textContent = "正在提交…";
      try {
        return await command("submit", { confirmed: true, version: w.version });
      } finally {
        if (dialog.open) dialog.close();
      }
    case "observe":
      el.textContent = "同步中…";
      return command("sync", { version: w.version, job: Number($("#job-id")?.value) || null });
    case "confirm-export":
      return modal(
        "写入独立实验分支？",
        `<p>更新 ${esc(w.contract.workload.branch)} 中的 flex_attention.yaml。不会提交、合并或改写 perf/flex。</p>`,
        btn("close", "取消") + btn("export", "写入配置", "fork", "primary"),
      );
    case "export":
      dialog.close();
      return command("export", {
        version: w.version,
        confirmed: true,
        candidateId: w.verification.candidateId,
      });
    case "probe-model": {
      const route = routeValue("probe");
      if (!route) throw new Error("请先选择模型。");
      const box = $("#test-result");
      box.textContent = "正在请求 " + route.model + "…";
      try {
        const result = await api("/models/test", route);
        box.textContent = `${route.model} 已返回有效 JSON。输入 ${count(result.usage.input)}，输出 ${count(result.usage.output)} Token。`;
      } catch (e) {
        box.textContent = "测试未通过。";
        throw e;
      }
      return;
    }
    case "signout":
      blockSkyDashboard("login");
      await api("/server/logout", {});
      ui.authToken = null;
      localStorage.removeItem("fow.authToken");
      return location.reload();
    case "save-auth-config":
      return saveAuthConfig("auth");
    case "import-work":
      return modal(
        "将本机旧任务关联到当前账号？",
        `<p>关联到 ${esc(ui.team.principal.handle)} 后，任务标题、分支、阶段名称、合同摘要和进度会向同组成员显示。原库保留；经验正文需要单独分享。</p>`,
        btn("close", "取消") + btn("import-confirm", "关联并同步", "check", "primary"),
      );
    case "import-confirm":
      await api("/server/import", { confirmed: true });
      dialog.close();
      ui.serverSession.legacyCount = 0;
      return sync(true);
    case "share-confirm":
      await api("/server/share", ui.sharing);
      dialog.close();
      return sync(true);
    case "new":
      ui.providers = (await api("/models")).providers;
      ui.localRepos = await api("/local/repositories").catch(() => ui.localRepos);
      return navigate("new");
    case "cancel":
      return ui.parent ? navigate("detail", ui.parent) : navigate("home");
    case "inherit":
      return navigate("new", null, w.work_id);
    case "tab":
      ui.tab = el.dataset.tab || "trace";
      return render();
    case "refresh":
      if (skyPanelActive()) loadSkyDashboard();
      if (ui.view !== "new") {
        ui.providers = (await api("/models")).providers;
        ui.flex = await api("/flex");
        ui.templates = await api("/templates");
        ui.localRepos = await api("/local/repositories").catch(() => ui.localRepos);
        ui.update = await api("/app/update").catch((e) => ({ available: false, error: e.message }));
        await Promise.all([
          loadBotsData().catch(() => {}),
          loadMonitorData().catch(() => {}),
          ui.view === "projects" && typeof loadProjectsData === "function"
            ? loadProjectsData({ silentRender: true }).catch(() => {})
            : Promise.resolve(),
        ]);
      }
      await sync(true);
      window.fowFeedback?.toast({ variant: "ok", message: "工作台数据已刷新。" });
      return;
    case "close":
      return dialog.close();
    case "freeze":
      return command("contract/freeze", { confirmed: true, digest: w.draft.digest, version: w.version });
    case "start":
    case "step":
    case "resume":
      return command(name, { version: w.version });
    case "pause":
      return command(name);
    case "cancel-run":
      if (isLocalRun(w)) {
        ui.cancelConfirmWorkId = w.work_id;
        render();
        requestAnimationFrame(() => $("#cancel-run-reason")?.focus());
        return;
      }
      return modal(
        "取消当前运行",
        `<p>取消 <code>${esc(w.work_id)}</code> 后将停止执行并保留现有日志与产物，不能再恢复运行。</p><label>取消原因（可选）<input id="cancel-run-reason" maxlength="300" placeholder="例如：需要切换分支或调整验收标准"></label>`,
        btn("close", "返回") + btn("confirm-cancel-run", "确认取消运行", "ban", "primary"),
      );
    case "dismiss-cancel-run":
      ui.cancelConfirmWorkId = null;
      return render();
    case "confirm-cancel-run":
      ui.cancelConfirmWorkId = null;
      return command("cancel", {
        version: w.version,
        reason: $("#cancel-run-reason")?.value?.trim() || "用户手动取消",
      });
    case "approve-local":
      return command("approve", { confirmed: true });
    case "contract":
      ui.tab = "contract";
      return render();
    case "confirm": {
      const winner = rowsFor(w).find((r) => r.won);
      return modal(
        "确认复测结果",
        `<p>${profile(w)} · 试验 ${winner.tag}</p><code>${config(winner.c.payload.config)}</code><p>复测 ${ms(winner.report.receipt.metrics.latencyMs)}，目标 ≤ ${ms(winner.report.targetMs)}。确认后可归档，供后续任务参考。不会修改仓库。</p>`,
        btn("close", "取消") + btn("approve", "确认此配置", "check", "primary"),
      );
    }
    case "approve":
    case "archive":
      return command(name, { candidateId: w.verification.candidateId });
    case "manifest": {
      const data = await api(`/works/${ui.id}/manifest`);
      return modal(
        "导出运行记录",
        `<p>当前快照 · ${profile(w)} · 含合同、搜索决策、逐次记录和确认结果。</p><textarea readonly id="snapshot" rows="15" aria-label="运行记录 JSON">${json(data)}</textarea>`,
        btn("copy", "复制清单", "copy") + btn("save-manifest", "保存 JSON", "download", "primary"),
      );
    }
    case "receipt": {
      const r = selectedRow(rowsFor(w));
      return modal(
        `试验 ${r.tag} · 原始记录`,
        `<textarea readonly id="snapshot" rows="17" aria-label="试验记录 JSON">${json({ candidate: r.c, decision: r.decision, trial: r.trial, verification: r.report })}</textarea>`,
        btn("copy", "复制记录", "copy", "primary"),
      );
    }
    case "copy":
      return copy("#snapshot", el);
    case "copy-brief":
      return copy("#brief", el);
    case "propose": {
      const data = await api(`/works/${ui.id}/brief`);
      const modelNotice = ui.model
        ? `<div class="provider-cost-disclosure is-compact">${icon("bolt")}<span>请求本机模型 <code>${esc(ui.model)}</code> 时，将使用本机对应模型源 Key 并按服务商计费。</span></div>`
        : "";
      modal(
        "加入模型提案",
        `<p>把合同与已测结果交给你的模型，再粘贴返回的 JSON。模型只建议参数，不决定验收结果。</p>${modelNotice}<textarea id="brief" aria-label="提案请求" readonly rows="5">${esc(data.prompt)}</textarea><div class="actions">${btn("copy-brief", "复制请求", "copy")}${ui.model ? btn("ollama", "请求 " + ui.model, "bolt") : ""}</div><label>模型返回的 JSON<textarea id="proposal" rows="6" placeholder="粘贴 1 至 3 组配置和合同摘要"></textarea></label>`,
        btn("close", "取消") + btn("admit", "加入本轮", "plus", "primary"),
      );
      dialog.dataset.version = w.version;
      return;
    }
    case "ollama": {
      const target = $("#proposal");
      target.value = JSON.stringify(await api(`/works/${ui.id}/propose`, {}), null, 2);
      return;
    }
    case "admit": {
      let proposal;
      try {
        proposal = JSON.parse($("#proposal").value);
      } catch {
        throw new Error("请输入完整的 JSON，保留 contractDigest 与 candidates。");
      }
      if (!proposal) throw new Error("请填写有效的模型提案。");
      return command("step", { version: Number(dialog.dataset.version), proposal });
    }
  }
}

document.addEventListener("keydown", (event) => {
  const tab = event.target.closest?.('[role="tab"]');
  if (!tab || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  const tabs = [...tab.parentElement.querySelectorAll('[role="tab"]')];
  const index = tabs.indexOf(tab);
  const next =
    event.key === "ArrowLeft"
      ? (index - 1 + tabs.length) % tabs.length
      : event.key === "ArrowRight"
        ? (index + 1) % tabs.length
        : event.key === "Home"
          ? 0
          : tabs.length - 1;
  event.preventDefault();
  tabs[next].focus();
  tabs[next].click();
});

document.addEventListener("click", (event) => {
  const el = event.target.closest("button") || event.target.closest(".run-row")?.querySelector("button");
  if (el && !(el.form && el.type === "submit")) action(() => handle(el), el);
});

document.addEventListener("submit", (event) => {
  event.preventDefault();
  action(() => saveForm(event.target));
});

async function startWorkspace() {
  try {
    ui.authConfig = await api("/server/config").catch(() => null);
    ui.serverSession = await api("/server/session").catch((e) => ({
      configured: true,
      error: e.message,
      devAvailable: e.devAvailable,
      diagnostic: e.diagnostic,
      login_mode: e.login_mode,
      server_url: e.server_url,
    }));
    if (!ui.serverSession.authenticated && ui.serverSession.login_mode === "local" && ui.authToken) {
      ui.authToken = null;
      localStorage.removeItem("fow.authToken");
    }
    if (!ui.serverSession.authenticated && (ui.serverSession.configured || ui.serverSession.login_mode === "local")) {
      renderLogin(ui.serverSession);
      return;
    }
    document.body.classList.remove("sign-in");
    const [health, models, flex, templatesData, overview, update, localRepos] = await Promise.all([
      api("/health"),
      api("/models"),
      api("/flex"),
      api("/templates"),
      api("/overview"),
      api("/app/update").catch((e) => ({ available: false, error: e.message })),
      api("/local/repositories").catch(() => ({ repositories: [], workflows: [] })),
    ]);
    ui.model = health.model;
    ui.update = update;
    ui.appVersion = health.version;
    ui.providers = models.providers;
    ui.flex = flex;
    ui.templates = templatesData;
    ui.localRepos = localRepos;
    applyOverview(overview);
    if (ui.view === "projects" && typeof loadProjectsData === "function" && ui.team && !ui.devMode) {
      await loadProjectsData({ silentRender: true }).catch(() => {});
    }
    render();
    if (ui.running) timer = setTimeout(poll, 300);
    if (ui.team) watchTeam();
  } catch (e) {
    showLoadError(e);
  }
}

action(startWorkspace);
