"use strict";
/* Independent Reusable Bot Library (大圆桌目录), Compact Avatar Popover,
 * 3-Tab Bot Editor (Single-String Soul, Logical vs Local Binding Separation,
 * Independent Cognitive Refinement, Non-Destructive Preflight), and Invite Flow.
 */

const GATE_MODE_LABELS = {
  none: "无需人工",
  before_start: "开始前确认",
  after_finish: "结束后验收",
  both: "起止均验收",
};

const REGIA_STATUS_LABELS = {
  idle: "空闲",
  busy: "忙碌",
  waiting_acceptance: "等待验收",
};

const BOT_DOMAINS = ["全部", "PallasKernels", "LLOScope", "开源框架适配", "通用"];
const PRESET_DOMAINS = ["PallasKernels", "LLOScope", "开源框架适配", "通用"];

const COMMON_TIMEZONES = [
  "Asia/Shanghai",
  "Asia/Tokyo",
  "Asia/Singapore",
  "UTC",
  "America/Los_Angeles",
  "America/New_York",
  "Europe/London",
  "Europe/Berlin",
];

const REFRESH_TIME_PRESETS = ["02:00", "06:00", "12:00", "21:30", "23:00"];

function gateModeLabel(mode) {
  return GATE_MODE_LABELS[mode] || "无需人工";
}

function defaultBotTimezone() {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (tz && typeof tz === "string" && tz.trim()) return tz.trim();
  } catch (_) {}
  return "Asia/Shanghai";
}

function formatBotTimestamp(ts) {
  if (!ts) return "—";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return String(ts);
  try {
    return d.toLocaleString("zh-CN", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch (_) {
    return String(ts);
  }
}
window.formatBotTimestamp = formatBotTimestamp;

function formatIdleDuration(seconds) {
  if (seconds == null || !Number.isFinite(seconds)) return "尚无调用";
  if (seconds < 60) return "刚刚活跃";
  if (seconds < 3600) return `空闲 ${Math.floor(seconds / 60)} 分钟`;
  if (seconds < 86400) return `空闲 ${Math.floor(seconds / 3600)} 小时`;
  return `空闲 ${Math.floor(seconds / 86400)} 天`;
}

function botModeBadge(mode) {
  if (mode === "code_only") {
    return `<span class="mode-badge is-code">${icon("code")}强代码约束 · 无 Agent</span>`;
  }
  return `<span class="mode-badge is-agent">${icon("bot")}Agent 驱动</span>`;
}

function regiaStatusPill(stats, showIdle = true) {
  const s = stats || {};
  const st = s.status || "idle";
  const countNum = Number.isInteger(s.invocation_count) ? s.invocation_count : 0;
  const idleText =
    st === "busy"
      ? `${s.active_run_count || 1} 个任务运行中`
      : st === "waiting_acceptance"
        ? "等待人工验收"
        : formatIdleDuration(s.idle_seconds);
  return `<span class="regia-pill is-${esc(st)}" title="累计复用 ${countNum} 次 · ${esc(idleText)}"><i class="regia-dot"></i><b>${esc(REGIA_STATUS_LABELS[st] || "空闲")}</b><small>累计复用 ${countNum} 次${showIdle ? " · " + esc(idleText) : ""}</small></span>`;
}

/* ---------------------------------------------------------------------------
 * Local Provider & Cost Resolution (NEVER exposes credentials, paths, localRef)
 * --------------------------------------------------------------------------- */
function fowResolveLocalProvider(runtime, executionMode = "agent") {
  if (executionMode === "code_only") {
    return {
      ok: true,
      code: "code_only",
      category: "代码执行",
      source: "本地确定性代码",
      model: null,
      costNotice: "强代码确定性执行，不调用 LLM，不产生本机模型费用。",
    };
  }
  const providers = Array.isArray(ui.providers) ? ui.providers : [];
  const ready = providers.filter((p) => Array.isArray(p.models) && p.models.length > 0);
  const logicalModel = String(runtime?.model || "").trim();
  const agentName = String(runtime?.agent || "codex").trim() || "codex";

  if (logicalModel) {
    const matched = ready.find((p) => p.models.includes(logicalModel));
    if (matched) {
      return {
        ok: true,
        code: "local_binding_ready",
        category: "本机绑定",
        source: matched.label || "本机模型源",
        model: logicalModel,
        wire: matched.wire || null,
        costNotice: `将通过本机来源「${matched.label}」调用 ${logicalModel}，按本机 Key/额度计费。`,
      };
    }
    return {
      ok: false,
      code: ready.length ? "model_not_in_local_provider" : "no_local_provider",
      category: ready.length ? "模型" : "本机绑定 / CLI",
      source: ready.length ? `已检测到 ${ready.length} 个本机源（未含该模型）` : "未检测到可用本机来源",
      model: logicalModel,
      costNotice: `本机暂未匹配到「${logicalModel}」的可用模型源，执行前请在「设置 → 模型连接」配置本机 Key。`,
    };
  }

  if (ready.length) {
    const preferred = ready.find((p) => p.agent === agentName) || ready[0];
    return {
      ok: true,
      code: "follow_task_provider",
      category: "本机绑定",
      source: `${preferred.label}${ready.length > 1 ? ` 等 ${ready.length} 个本机源` : ""}`,
      model: "随任务分配",
      wire: preferred.wire || null,
      costNotice: `未指定固定模型；运行时沿用任务选定的本机来源（如 ${preferred.label}），按本机 Key/额度计费。`,
    };
  }

  return {
    ok: false,
    code: "no_local_provider",
    category: "本机绑定 / CLI",
    source: "未检测到本机模型源",
    model: "随任务分配",
    costNotice: "当前设备未检测到已就绪的模型来源或 CLI 绑定；执行 Agent Bot 前请先在「设置」中配置本机 Key。",
  };
}
window.fowResolveLocalProvider = fowResolveLocalProvider;

/* ---------------------------------------------------------------------------
 * Single-String Soul Parsing & Composing (preserves legacy free text verbatim)
 * --------------------------------------------------------------------------- */
function parseSoulSlots(rawSoul) {
  const text = String(rawSoul ?? "");
  if (!text.trim()) {
    return { parseable: true, duty: "", boundary: "", tradeoff: "", raw: "" };
  }
  const lines = text
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  let duty = "";
  let boundary = "";
  let tradeoff = "";
  for (const line of lines) {
    const mDuty = line.match(/^职责\s*[:：]\s*(.*)$/);
    const mBoundary = line.match(/^边界\s*[:：]\s*(.*)$/);
    const mTradeoff = line.match(/^取舍\s*[:：]\s*(.*)$/);
    if (mDuty) duty = duty ? `${duty} ${mDuty[1]}` : mDuty[1];
    else if (mBoundary) boundary = boundary ? `${boundary} ${mBoundary[1]}` : mBoundary[1];
    else if (mTradeoff) tradeoff = tradeoff ? `${tradeoff} ${mTradeoff[1]}` : mTradeoff[1];
    else return { parseable: false, duty: "", boundary: "", tradeoff: "", raw: text };
  }
  if (!duty && !boundary && !tradeoff) {
    return { parseable: false, duty: "", boundary: "", tradeoff: "", raw: text };
  }
  return { parseable: true, duty, boundary, tradeoff, raw: text };
}

function composeSoulSlots(duty, boundary, tradeoff) {
  const parts = [];
  if (String(duty || "").trim()) parts.push(`职责：${String(duty).trim()}`);
  if (String(boundary || "").trim()) parts.push(`边界：${String(boundary).trim()}`);
  if (String(tradeoff || "").trim()) parts.push(`取舍：${String(tradeoff).trim()}`);
  return parts.join("\n");
}

/* ---------------------------------------------------------------------------
 * Bot Normalization, Versioning & Permissions
 * --------------------------------------------------------------------------- */
function normalizeBotList(rawBots) {
  const list = Array.isArray(rawBots) ? rawBots : [];
  const grouped = new Map();
  for (const item of list) {
    if (!item || !item.bot_id) continue;
    const bid = item.bot_id;
    const ver = Number(item.version || 1);
    const existing = grouped.get(bid);
    if (!existing) {
      grouped.set(bid, { primary: item, rows: [item] });
    } else {
      existing.rows.push(item);
      if (ver > Number(existing.primary.version || 1)) {
        existing.primary = item;
      }
    }
  }
  const result = [];
  for (const { primary, rows } of grouped.values()) {
    const snapMap = new Map();
    if (Array.isArray(primary.versions)) {
      for (const v of primary.versions) {
        if (v && typeof v === "object" && v.version != null) {
          snapMap.set(Number(v.version), v);
        } else if (v != null && Number.isFinite(Number(v))) {
          const vn = Number(v);
          if (!snapMap.has(vn)) snapMap.set(vn, { version: vn });
        }
      }
    }
    for (const r of rows) {
      const vn = Number(r.version || 1);
      const prev = snapMap.get(vn) || {};
      snapMap.set(vn, { ...prev, ...r, version: vn });
    }
    const primaryVer = Number(primary.version || 1);
    if (!snapMap.has(primaryVer)) {
      snapMap.set(primaryVer, { ...primary, version: primaryVer });
    }
    const sortedVersions = [...snapMap.keys()].sort((a, b) => a - b);
    const latestVer = Number(primary.latest_version ?? sortedVersions[sortedVersions.length - 1] ?? primaryVer);
    const normalizedVersions = sortedVersions.map((vn) => {
      const snap = snapMap.get(vn) || { version: vn };
      return { ...snap, version: vn };
    });
    result.push({
      ...primary,
      version: primaryVer,
      latest_version: latestVer,
      versions: normalizedVersions,
    });
  }
  return result;
}

function getBotVersionSnapshots(bot) {
  const raw = Array.isArray(bot?.versions) ? bot.versions : [];
  if (!raw.length) return [{ ...bot, version: Number(bot?.version || 1) }];
  const map = new Map();
  for (const item of raw) {
    if (item && typeof item === "object" && item.version != null) {
      map.set(Number(item.version), item);
    } else if (item != null && Number.isFinite(Number(item))) {
      map.set(Number(item), { version: Number(item) });
    }
  }
  const curVer = Number(bot?.version || 1);
  if (!map.has(curVer)) map.set(curVer, { version: curVer });
  return [...map.keys()]
    .sort((a, b) => a - b)
    .map((vn) => ({ ...map.get(vn), version: vn }));
}

function getActiveBotView(bot) {
  const snaps = getBotVersionSnapshots(bot);
  const latestVer = Number(bot.latest_version ?? snaps[snaps.length - 1]?.version ?? bot.version ?? 1);
  const pickedVer = ui.selectedBotVersions?.[bot.bot_id];
  const snap =
    snaps.find((s) => s.version === pickedVer) ||
    snaps.find((s) => s.version === latestVer) ||
    snaps[snaps.length - 1];
  const merged = {
    ...bot,
    ...snap,
    bot_id: bot.bot_id,
    version: Number(snap?.version ?? bot.version ?? 1),
    latest_version: latestVer,
    versions: snaps,
    runtime_stats: bot.runtime_stats,
    source: snap?.source ?? bot.source,
  };
  return { view: merged, snapshot: snap, snapshots: snaps, latestVer };
}

function botServerEditPermission(bot, snapshot = null) {
  const latestVer = Number(bot.latest_version ?? bot.version ?? 1);
  const activeVer = Number(snapshot?.version ?? bot.version ?? 1);
  if (activeVer !== latestVer) {
    return { allowed: false, reason: "historical" };
  }
  if (bot.source === "builtin" || bot.source === "asset") {
    return { allowed: false, reason: "builtin" };
  }
  const snapCanEdit =
    snapshot && typeof snapshot === "object" && "can_edit" in snapshot
      ? snapshot.can_edit
      : snapshot && typeof snapshot === "object" && "canEdit" in snapshot
        ? snapshot.canEdit
        : undefined;
  const rootCanEdit =
    "can_edit" in bot ? bot.can_edit : "canEdit" in bot ? bot.canEdit : undefined;
  const explicitCanEdit = snapCanEdit !== undefined ? snapCanEdit : rootCanEdit;
  if (explicitCanEdit !== undefined) {
    return explicitCanEdit === true
      ? { allowed: true, reason: "allowed" }
      : { allowed: false, reason: "forbidden" };
  }
  const hasExplicitCapability = Boolean(
    ui.botCapabilities?.version_edit ||
      ui.botCapabilities?.bot_edit ||
      bot.supports_version_edit === true ||
      bot.edit_endpoint,
  );
  const snapEditable =
    snapshot && typeof snapshot === "object" && "editable" in snapshot
      ? snapshot.editable
      : undefined;
  const explicitEditable = snapEditable !== undefined ? snapEditable : bot.editable;
  if (hasExplicitCapability && explicitEditable === true) {
    return { allowed: true, reason: "allowed" };
  }
  if (explicitEditable === false) {
    return { allowed: false, reason: "forbidden" };
  }
  return { allowed: false, reason: "unsupported" };
}

function botCreatorLabel(view, rootBot = null) {
  const candidates = [
    view?.created_by,
    view?.createdBy,
    view?.author,
    rootBot?.created_by,
    rootBot?.createdBy,
    rootBot?.author,
  ];
  for (const val of candidates) {
    if (val != null) {
      const s = String(val).trim();
      if (s && s.toLowerCase() !== "null" && s.toLowerCase() !== "undefined") {
        return s;
      }
    }
  }
  const src = view?.source || rootBot?.source;
  if (src === "builtin" || src === "asset") return "系统内置";
  return "未知";
}

function cleanBotText(val) {
  if (val === null || val === undefined) return null;
  const s = String(val).trim();
  if (!s || s.toLowerCase() === "null" || s.toLowerCase() === "undefined") return null;
  return s;
}

function botMemoryRefreshSummary(view) {
  const refreshTime = cleanBotText(view?.memory_refresh_time ?? view?.memoryRefreshTime);
  const rawStatus = cleanBotText(view?.memory_refresh_status ?? view?.memoryRefreshStatus);
  const runtimeEnabled =
    (view?.memory_refresh_enabled_runtime ?? view?.memoryRefreshEnabledRuntime) === true;
  const tz = cleanBotText(view?.memory_refresh_timezone ?? view?.memoryRefreshTimezone) || defaultBotTimezone();
  const lastAt = cleanBotText(view?.last_refreshed_at ?? view?.lastRefreshedAt);
  const nextAt = cleanBotText(view?.next_refresh_at ?? view?.nextRefreshAt);
  const lastErr = cleanBotText(view?.last_refresh_error ?? view?.lastRefreshError);
  const rawCount = view?.last_refresh_entry_count ?? view?.lastRefreshEntryCount;
  const entryCount =
    rawCount !== null && rawCount !== undefined && rawCount !== "" && Number.isFinite(Number(rawCount))
      ? Number(rawCount)
      : null;

  if (rawStatus === "disabled" || (!refreshTime && !rawStatus)) {
    return {
      enabled: false,
      runtimeEnabled,
      state: "disabled",
      verified: false,
      text: "未开启",
    };
  }

  if (refreshTime && (!runtimeEnabled || rawStatus === "unavailable")) {
    return {
      enabled: true,
      runtimeEnabled: false,
      state: "unavailable",
      verified: false,
      text: `每日 ${refreshTime} (${tz}) · 刷新时间已保存，自动刷新未接通`,
    };
  }

  if (!runtimeEnabled || rawStatus === "unavailable") {
    return {
      enabled: false,
      runtimeEnabled: false,
      state: "unavailable",
      verified: false,
      text: "自动刷新未接通",
    };
  }

  const schedulePrefix = refreshTime ? `每日 ${refreshTime} (${tz})` : "记忆自动刷新";
  const lastPart = lastAt ? `上次成功：${formatBotTimestamp(lastAt)}` : null;
  const nextPart = nextAt ? `下次刷新：${formatBotTimestamp(nextAt)}` : null;
  const countPart = entryCount !== null ? `写入 ${entryCount} 条` : null;

  if (rawStatus === "running") {
    return {
      enabled: true,
      runtimeEnabled: true,
      state: "running",
      verified: Boolean(lastAt),
      text: `${schedulePrefix} · 正在刷新记忆…`,
    };
  }

  if (rawStatus === "succeeded") {
    const parts = [`${schedulePrefix} · 自动刷新正常`];
    if (lastPart) parts.push(lastPart);
    if (countPart) parts.push(countPart);
    if (nextPart) parts.push(nextPart);
    return {
      enabled: true,
      runtimeEnabled: true,
      state: "succeeded",
      verified: Boolean(lastAt),
      text: parts.join(" · "),
    };
  }

  if (rawStatus === "failed") {
    const parts = [`${schedulePrefix} · 上次刷新失败`];
    if (lastErr) parts.push(lastErr);
    if (lastPart) parts.push(lastPart);
    if (nextPart) parts.push(nextPart);
    return {
      enabled: true,
      runtimeEnabled: true,
      state: "failed",
      verified: Boolean(lastAt),
      text: parts.join(" · "),
    };
  }

  const parts = [`${schedulePrefix} · 已接入调度`];
  if (nextPart) parts.push(nextPart);
  if (lastPart) parts.push(lastPart);
  if (countPart) parts.push(countPart);
  return {
    enabled: true,
    runtimeEnabled: true,
    state: "scheduled",
    verified: Boolean(lastAt),
    text: parts.join(" · "),
  };
}
window.botMemoryRefreshSummary = botMemoryRefreshSummary;

function botCanTriggerMemoryRefresh(bot, snapshot = null) {
  if (!bot) return false;
  const latestVer = Number(bot.latest_version ?? bot.version ?? 1);
  const activeVer = Number(snapshot?.version ?? bot.version ?? 1);
  if (activeVer !== latestVer) return false;

  const runtimeEnabled =
    (snapshot && "memory_refresh_enabled_runtime" in snapshot
      ? snapshot.memory_refresh_enabled_runtime
      : bot.memory_refresh_enabled_runtime) === true;
  const status = cleanBotText(
    snapshot && "memory_refresh_status" in snapshot
      ? snapshot.memory_refresh_status
      : bot.memory_refresh_status,
  );
  if (!runtimeEnabled || status === "unavailable") return false;

  const canRefresh =
    snapshot && snapshot.can_refresh_memory != null
      ? snapshot.can_refresh_memory
      : bot.can_refresh_memory != null
        ? bot.can_refresh_memory
        : undefined;
  if (canRefresh !== undefined) return canRefresh === true;

  const canEdit =
    snapshot && snapshot.can_edit != null
      ? snapshot.can_edit
      : snapshot && snapshot.canEdit != null
        ? snapshot.canEdit
        : bot.can_edit != null
          ? bot.can_edit
          : bot.canEdit != null
            ? bot.canEdit
            : undefined;
  if (canEdit !== undefined) return canEdit === true;

  const editable =
    snapshot && snapshot.editable != null ? snapshot.editable : bot.editable;
  return editable === true;
}
window.botCanTriggerMemoryRefresh = botCanTriggerMemoryRefresh;

function renderBotAvatar(bot, size = 40, extraClass = "") {
  if (typeof window.botAvatarHtml === "function") {
    return window.botAvatarHtml(bot, size, extraClass);
  }
  return icon(bot?.execution_mode === "code_only" ? "code" : "bot");
}

function botPermissionBadge(perm) {
  if (perm.allowed) {
    return `<span class="bot-perm-chip is-editable" data-bot-perm="editable">${icon("edit")}可编辑</span>`;
  }
  if (perm.reason === "historical") {
    return `<span class="bot-perm-chip is-readonly" data-bot-perm="historical">历史版本只读</span>`;
  }
  if (perm.reason === "builtin") {
    return `<span class="bot-perm-chip is-readonly" data-bot-perm="builtin">内置只读</span>`;
  }
  if (perm.reason === "forbidden") {
    return `<span class="bot-perm-chip is-readonly" data-bot-perm="forbidden">无编辑权限</span>`;
  }
  return `<span class="bot-perm-chip is-readonly" data-bot-perm="unsupported">只读</span>`;
}

/* ---------------------------------------------------------------------------
 * Formal Cognitive Review Flow (Team Hub Authoritative, Strictly Non-Optimistic)
 * Routes:
 *   GET  /api/v2/teams/{teamId}/cognitive/reviews
 *   POST /api/v2/teams/{teamId}/cognitive/reviews              (body STRICTLY { runId, observation })
 *   POST /api/v2/teams/{teamId}/cognitive/reviews/{id}/approve
 *   POST /api/v2/teams/{teamId}/cognitive/reviews/{id}/revoke
 *   GET  /api/v2/teams/{teamId}/cognitive/snapshots/latest?botId=&botVersion=
 * --------------------------------------------------------------------------- */
function currentCognitiveTeamId() {
  if (ui.devMode || !ui.team) return null;
  const tid = ui.team?.principal?.teamId || ui.team?.principal?.team || null;
  return tid ? String(tid).trim() : null;
}

function ensureCognitiveState() {
  if (!ui.cognitiveState) {
    ui.cognitiveState = {
      teamId: null,
      loading: false,
      error: null,
      reviews: [],
      latestByKey: {},
      loadedKeys: new Set(),
    };
  }
  return ui.cognitiveState;
}

async function loadBotCognitiveState(botId, botVersion, { force = false, rerender = true } = {}) {
  const teamId = currentCognitiveTeamId();
  const state = ensureCognitiveState();
  if (!teamId || !botId) return null;
  const ver = Number(botVersion || 1);
  const key = `${teamId}:${botId}@${ver}`;
  if (!force && state.teamId === teamId && state.loadedKeys.has(key)) {
    return state;
  }
  if (state.teamId !== teamId) {
    state.teamId = teamId;
    state.reviews = [];
    state.latestByKey = {};
    state.loadedKeys = new Set();
  }
  state.loading = true;
  state.error = null;
  const snapKey = `${botId}@${ver}`;
  try {
    const [reviewsRes, latestRes] = await Promise.all([
      api(`/teams/${encodeURIComponent(teamId)}/cognitive/reviews`).catch((err) => ({ __error: err })),
      api(
        `/teams/${encodeURIComponent(teamId)}/cognitive/snapshots/latest?botId=${encodeURIComponent(botId)}&botVersion=${encodeURIComponent(ver)}`,
      ).catch((err) => (err.status === 404 ? { __notFound: true } : { __error: err })),
    ]);
    if (reviewsRes && reviewsRes.__error) {
      state.error = reviewsRes.__error;
    } else if (reviewsRes && Array.isArray(reviewsRes.reviews)) {
      state.reviews = reviewsRes.reviews;
    }
    if (latestRes && latestRes.__notFound) {
      state.latestByKey[snapKey] = { found: false, snapshot: null };
    } else if (latestRes && latestRes.__error) {
      state.latestByKey[snapKey] = { found: false, snapshot: null, error: latestRes.__error };
    } else if (latestRes && typeof latestRes === "object") {
      state.latestByKey[snapKey] = { found: true, snapshot: latestRes };
    }
    state.loadedKeys.add(key);
  } finally {
    state.loading = false;
  }
  if (rerender && ui.view === "bots" && !dialog.open) {
    render();
  }
  return state;
}
window.loadBotCognitiveState = loadBotCognitiveState;

function formatObservationLines(obs) {
  if (!obs || typeof obs !== "object") return "";
  const lines = [];
  const cond = obs.condition ?? obs["条件"];
  const act = obs.action ?? obs["做法"] ?? obs["下次做法"];
  const evi = obs.evidence ?? obs["依据"] ?? obs["依据结果"];
  if (cond) lines.push(`<div><b>条件：</b>${esc(cond)}</div>`);
  if (act) lines.push(`<div><b>下次做法：</b>${esc(act)}</div>`);
  if (evi) lines.push(`<div><b>依据结果：</b>${esc(evi)}</div>`);
  for (const [k, v] of Object.entries(obs)) {
    if (["condition", "action", "evidence", "条件", "做法", "下次做法", "依据", "依据结果"].includes(k)) continue;
    if (v == null || v === "") continue;
    lines.push(`<div><b>${esc(k)}：</b>${esc(typeof v === "object" ? JSON.stringify(v) : v)}</div>`);
  }
  return lines.join("");
}

function renderCognitiveSectionHtml(botView, { compact = false, allowReviewActions = false } = {}) {
  const teamId = currentCognitiveTeamId();
  const policyText =
    "每个新任务结束后按 Bot 与任务去重，默认零新增、最多提炼 1 条高信噪比要点（条件 / 下次做法 / 依据结果），灵魂不自动改写。";

  // Local-only / dev mode: never invent fake teamId or fire failing requests
  if (!teamId) {
    return `<div class="bot-cognitive-card" data-cognitive-panel>
      <div class="spread">
        <strong>${icon("memory")} 认知整理（任务后提炼 · 独立于定时记忆刷新）</strong>
        <span class="meta-chip">尚无认知沉淀</span>
      </div>
      <p class="bot-cognitive-policy">${policyText}</p>
      <div class="bot-cognitive-empty" data-cognitive-empty="local" data-cognitive-status="local_only">
        <strong>仅团队模式支持认知审核提交流程</strong>
        <span>连接团队 Hub 登录后，可提交任务观察、执行审核批准/撤回，并查看当前精确版本的可注入快照。</span>
      </div>
    </div>`;
  }

  const state = ensureCognitiveState();
  const botId = botView.bot_id;
  const botVer = Number(botView.version || 1);
  const snapKey = `${botId}@${botVer}`;
  const loadKey = `${teamId}:${snapKey}`;

  // Trigger authoritative fetch lazily on first view of this (teamId, botId, botVersion)
  if (allowReviewActions && !state.loading && (state.teamId !== teamId || !state.loadedKeys.has(loadKey))) {
    setTimeout(() => {
      loadBotCognitiveState(botId, botVer, { force: false, rerender: true }).catch(() => {});
    }, 0);
  }

  const latestEntry = state.latestByKey[snapKey] || null;
  const latestSnap =
    latestEntry?.found &&
    latestEntry.snapshot &&
    !latestEntry.snapshot.revoked &&
    String(latestEntry.snapshot.botId) === String(botId) &&
    Number(latestEntry.snapshot.botVersion) === botVer
      ? latestEntry.snapshot
      : null;

  const botReviews = (state.reviews || []).filter((r) => String(r.botId) === String(botId));
  const draft = ui.cogDraft && ui.cogDraft.botId === botId ? ui.cogDraft : { runId: "", condition: "", action: "", evidence: "" };
  const runChoices = (ui.works || []).filter((w) => !w.teamRecord);

  const latestCardHtml = latestSnap
    ? `<div class="bot-cognitive-snapshot is-injectable" data-cognitive-latest data-cognitive-injectable="true">
        <div class="spread">
          <strong>✓ 已批准 · 可注入（精确版本 v${botVer}）</strong>
          <span class="meta-chip">${esc(latestSnap.snapshotId || "snapshot")}</span>
        </div>
        ${formatObservationLines(latestSnap.observation)}
        <small>${[
          latestSnap.approvedBy ? `批准人：${latestSnap.approvedBy}` : null,
          latestSnap.version != null ? `快照 v${latestSnap.version}` : null,
          latestSnap.createdAt ? formatBotTimestamp(latestSnap.createdAt) : null,
        ]
          .filter(Boolean)
          .join(" · ")}</small>
      </div>`
    : `<div class="bot-cognitive-empty" data-cognitive-latest data-cognitive-injectable="false">
        <strong>○ 当前精确版本（v${botVer}）暂无可注入快照</strong>
        <span>当前精确版本暂无已批准且未撤回的快照（默认零新增为正常结果）。待审核或已撤回条目绝不注入。</span>
      </div>`;

  const reviewsHtml = state.error
    ? window.fowFeedback?.formatErrorHtml(state.error, {
        retryAction: "refresh-cognitive-reviews",
        retryAttrs: `data-bot-id="${esc(botId)}" data-bot-version="${botVer}"`,
      }) || `<p class="warning">${esc(state.error.message || "无法读取认知审核列表")}</p>`
    : botReviews.length
      ? `<div class="bot-cognitive-reviews" data-cognitive-reviews-list>
          ${botReviews
            .map((r) => {
              const st = String(r.status || "pending").toLowerCase();
              const isExactVer = Number(r.botVersion) === botVer;
              const isLiveInjectable =
                st === "approved" &&
                isExactVer &&
                Boolean(latestSnap && latestSnap.snapshotId && latestSnap.snapshotId === r.snapshotId);
              const badgeHtml =
                st === "approved"
                  ? isLiveInjectable
                    ? `<span class="cog-status-badge is-approved" data-cog-status-label="approved">✓ 已批准 · 可注入（精确版本）</span>`
                    : `<span class="cog-status-badge is-approved" data-cog-status-label="approved">✓ 已批准（v${Number(r.botVersion || 1)}）</span>`
                  : st === "revoked"
                    ? `<span class="cog-status-badge is-revoked" data-cog-status-label="revoked">✕ 已撤回（已停用注入）</span>`
                    : `<span class="cog-status-badge is-pending" data-cog-status-label="pending">◌ 待审核（不可注入）</span>`;
              const actionButtons = allowReviewActions
                ? st === "pending"
                  ? `<button type="button" class="primary cog-act-btn" data-action="approve-cognitive-review" data-review-id="${esc(r.reviewId)}" data-bot-id="${esc(botId)}" data-bot-version="${botVer}">批准</button>`
                  : st === "approved"
                    ? `<button type="button" class="cog-act-btn" data-action="revoke-cognitive-review" data-review-id="${esc(r.reviewId)}" data-bot-id="${esc(botId)}" data-bot-version="${botVer}">撤回</button>`
                    : ""
                : "";
              return `<article class="bot-cognitive-record is-${esc(st)}" data-cognitive-review-id="${esc(r.reviewId || "")}" data-cognitive-status="${esc(st)}">
                <div class="spread">
                  <strong>Run: <code>${esc(r.runId || "—")}</code> · v${Number(r.botVersion || 1)}</strong>
                  ${badgeHtml}
                </div>
                ${formatObservationLines(r.observation)}
                <div class="spread cog-record-foot">
                  <small>${[
                    r.taskId ? `任务 ${r.taskId}` : null,
                    r.submittedBy ? `提交人 ${r.submittedBy}` : null,
                    r.approvedBy && st !== "pending" ? `批准人 ${r.approvedBy}` : null,
                    r.evidenceDigest ? `摘要 ${String(r.evidenceDigest).slice(0, 10)}` : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}</small>
                  <div class="cog-record-actions">${actionButtons}</div>
                </div>
              </article>`;
            })
            .join("")}
        </div>`
      : `<div class="bot-cognitive-empty" data-cognitive-empty="none">
          <strong>${state.loading ? "正在加载认知审核记录…" : "尚无认知审核记录"}</strong>
          <span>${state.loading ? "正在从团队 Hub 获取权威审核状态与最新快照。" : "从下方提交任务观察（仅上传 runId 与脱敏 observation），待授权审核人批准后才生成精确版本可注入快照。"}</span>
        </div>`;

  const submitFormHtml = allowReviewActions
    ? `<div class="cog-submit-box" id="cognitive-review-form" data-cog-form-bot="${esc(botId)}">
        <div class="spread" style="margin-bottom:6px">
          <strong>提交认知观察（待审核）</strong>
          <small>仅发送 runId 与 observation，Bot 与版本由服务端绑定推导</small>
        </div>
        <label>关联 Run ID（必填）
          <input type="text" id="cog-run-id" list="cog-run-options" value="${esc(draft.runId || "")}" placeholder="输入或选择已执行的 Run ID" autocomplete="off">
          <datalist id="cog-run-options">
            ${runChoices.map((w) => `<option value="${esc(w.work_id)}">${esc(w.title)}</option>`).join("")}
          </datalist>
        </label>
        <div class="cog-obs-grid">
          <label>条件（condition）<input type="text" id="cog-obs-condition" value="${esc(draft.condition || "")}" placeholder="触发条件，例如：HBM 带宽受限且序列长度 >= 4096"></label>
          <label>下次做法（action）<input type="text" id="cog-obs-action" value="${esc(draft.action || "")}" placeholder="建议做法，例如：优先尝试 8 头分组与分块 512"></label>
          <label>依据结果（evidence）<input type="text" id="cog-obs-evidence" value="${esc(draft.evidence || "")}" placeholder="依据结果，例如：Roofline 达成率提升至 68%"></label>
        </div>
        <div id="cog-review-error" role="alert" tabindex="-1" hidden></div>
        <div class="cog-submit-actions">
          <button type="button" class="plain" data-action="refresh-cognitive-reviews" data-bot-id="${esc(botId)}" data-bot-version="${botVer}">${icon("refresh")}刷新审核</button>
          <button type="button" class="primary" data-action="submit-cognitive-review" data-bot-id="${esc(botId)}" data-bot-version="${botVer}">${icon("check")}提交审核</button>
        </div>
      </div>`
    : "";

  return `<div class="bot-cognitive-card" data-cognitive-panel data-cognitive-team="${esc(teamId)}">
    <div class="spread">
      <strong>${icon("memory")} 认知整理（任务后提炼 · 独立于定时记忆刷新）</strong>
      <span class="meta-chip">${latestSnap ? "已批准 · 可注入" : botReviews.length ? `${botReviews.length} 条记录` : "尚无认知沉淀"}</span>
    </div>
    <p class="bot-cognitive-policy">${policyText}</p>
    ${latestCardHtml}
    ${reviewsHtml}
    ${submitFormHtml}
  </div>`;
}

function showCognitiveError(err, path) {
  const box = document.getElementById("cog-review-error");
  if (box) {
    box.hidden = false;
    if (window.fowFeedback?.formatErrorHtml) {
      box.innerHTML = window.fowFeedback.formatErrorHtml(err, { path, teamContext: true });
    } else {
      box.textContent = err.message;
    }
    box.focus();
  }
  window.fowFeedback?.toastError?.(err, {
    title: "认知审核操作失败",
    path,
    teamContext: true,
  });
}

async function submitCognitiveReviewAction(botId, botVersion) {
  const teamId = currentCognitiveTeamId();
  if (!teamId) throw new Error("仅团队模式支持认知审核提交流程。");
  const runId = String(document.getElementById("cog-run-id")?.value || "").trim();
  const condition = String(document.getElementById("cog-obs-condition")?.value || "").trim();
  const actionText = String(document.getElementById("cog-obs-action")?.value || "").trim();
  const evidence = String(document.getElementById("cog-obs-evidence")?.value || "").trim();

  // Preserve draft in case of validation or non-2xx server error
  ui.cogDraft = { botId, runId, condition, action: actionText, evidence };

  const observation = {};
  if (condition) observation.condition = condition;
  if (actionText) observation.action = actionText;
  if (evidence) observation.evidence = evidence;

  const path = `/teams/${encodeURIComponent(teamId)}/cognitive/reviews`;
  if (!runId) {
    showCognitiveError(Object.assign(new Error("请填写关联的 Run ID。"), { status: 400, source: "task" }), path);
    return;
  }
  if (!Object.keys(observation).length) {
    showCognitiveError(
      Object.assign(new Error("请至少填写一项脱敏观察内容（条件 / 下次做法 / 依据结果）。"), { status: 400, source: "task" }),
      path,
    );
    return;
  }

  let res;
  try {
    // STRICT CONTRACT: body MUST ONLY contain { runId, observation }!
    res = await api(path, { runId, observation });
  } catch (err) {
    showCognitiveError(err, path);
    return;
  }

  ui.cogDraft = null;
  await loadBotCognitiveState(botId, botVersion, { force: true, rerender: false });
  render();
  window.fowFeedback?.toast?.({
    variant: "ok",
    message: res?.duplicate
      ? "该任务的认知审核记录已存在（待审核 · 不可注入）。"
      : "已提交认知审核（当前状态：待审核 · 不可注入）。",
  });
}

async function decideCognitiveReviewAction(decision, reviewId, botId, botVersion) {
  const teamId = currentCognitiveTeamId();
  if (!teamId || !reviewId) return;
  const path = `/teams/${encodeURIComponent(teamId)}/cognitive/reviews/${encodeURIComponent(reviewId)}/${decision}`;
  try {
    await api(path, {});
  } catch (err) {
    showCognitiveError(err, path);
    return;
  }
  await loadBotCognitiveState(botId, botVersion, { force: true, rerender: false });
  render();
  window.fowFeedback?.toast?.({
    variant: "ok",
    message:
      decision === "approve"
        ? "已批准认知审核，当前精确版本快照现已可注入。"
        : "已撤回认知审核，该快照已停用注入。",
  });
}

/* ---------------------------------------------------------------------------
 * Version Diff Helper (direct text diff for soul & key config fields)
 * --------------------------------------------------------------------------- */
function renderBotVersionDiffHtml(activeView, snapshots) {
  if (!Array.isArray(snapshots) || snapshots.length < 2) return "";
  const idx = snapshots.findIndex((s) => Number(s.version) === Number(activeView.version));
  const prevSnap = idx > 0 ? snapshots[idx - 1] : snapshots[snapshots.length - 1];
  if (!prevSnap || Number(prevSnap.version) === Number(activeView.version)) return "";

  const diffs = [];
  const compareText = (label, oldVal, newVal) => {
    const a = String(oldVal ?? "").trim();
    const b = String(newVal ?? "").trim();
    if (a === b) return;
    diffs.push(
      `<div class="bot-diff-field"><b>${esc(label)}</b>${a ? `<div class="bot-diff-line is-del">- ${esc(a)}</div>` : ""}${b ? `<div class="bot-diff-line is-add">+ ${esc(b)}</div>` : ""}</div>`,
    );
  };
  compareText("灵魂（Soul）", prevSnap.soul, activeView.soul);
  compareText("执行模式", prevSnap.execution_mode, activeView.execution_mode);
  compareText(
    "逻辑模型",
    prevSnap.runtime?.model || prevSnap.model || "",
    activeView.runtime?.model || activeView.model || "",
  );
  compareText("代码入口", prevSnap.code_entrypoint, activeView.code_entrypoint);
  compareText("记忆引用", prevSnap.memory_ref, activeView.memory_ref);
  compareText("验收门禁", gateModeLabel(prevSnap.acceptance_gate?.mode), gateModeLabel(activeView.acceptance_gate?.mode));

  return `<div class="bot-diff-box" data-bot-version-diff>
    <div class="spread">
      <strong>版本对比：v${prevSnap.version} → v${activeView.version}</strong>
      <small>${diffs.length ? `${diffs.length} 项变更` : "核心配置无文本差异"}</small>
    </div>
    ${diffs.length ? diffs.join("") : '<small class="muted-inline">灵魂与核心运行配置与对比版本一致。</small>'}
  </div>`;
}

/* ---------------------------------------------------------------------------
 * Joined Tasks Tracking (Authoritative roundtable + session receipts)
 * --------------------------------------------------------------------------- */
function getJoinedRunsForBot(botId) {
  const joinedMap = new Map();
  const works = Array.isArray(ui.works) ? ui.works : [];
  for (const w of works) {
    if (w.teamRecord) continue;
    const live = ui.runLive?.[w.work_id];
    const members = Array.isArray(live?.roundtable) ? live.roundtable : [];
    if (members.some((m) => (m.bot_id || m.botId) === botId)) {
      joinedMap.set(w.work_id, {
        workId: w.work_id,
        title: w.title,
        status: w.status,
      });
    }
  }
  const tracked = ui.invitedRunsByBot?.[botId];
  if (tracked instanceof Set) {
    for (const wid of tracked) {
      if (!joinedMap.has(wid)) {
        const w = works.find((x) => x.work_id === wid);
        if (w) joinedMap.set(wid, { workId: w.work_id, title: w.title, status: w.status });
      }
    }
  } else if (Array.isArray(tracked)) {
    for (const wid of tracked) {
      if (!joinedMap.has(wid)) {
        const w = works.find((x) => x.work_id === wid);
        if (w) joinedMap.set(wid, { workId: w.work_id, title: w.title, status: w.status });
      }
    }
  }
  return [...joinedMap.values()];
}

async function openTaskRoundtableSafe(workId) {
  if (!workId) return;
  if (typeof window.openTaskRoundtable === "function") {
    try {
      await window.openTaskRoundtable(workId);
      return;
    } catch (err) {
      window.fowFeedback?.toastError?.(err, { title: "无法打开任务圆桌" });
      return;
    }
  }
  const w = (ui.works || []).find((x) => x.work_id === workId);
  if (!w) {
    window.fowFeedback?.toast({
      variant: "warn",
      message: `未在当前列表找到任务 ${workId}，请刷新工作台后重试。`,
    });
    return;
  }
  ui.tab = "artifacts";
  navigate("detail", workId);
  setTimeout(() => {
    const rt = document.getElementById("roundtable-panel");
    if (rt) rt.scrollIntoView({ behavior: window.fowFeedback?.prefersReducedMotion?.() ? "auto" : "smooth", block: "start" });
  }, 60);
}

/* ---------------------------------------------------------------------------
 * Bot Library List & Detail Drawer (with Capability Discovery Chips)
 * --------------------------------------------------------------------------- */
function filteredBots() {
  const all = normalizeBotList(ui.bots || []);
  const domain = ui.botDomain || "全部";
  const mode = ui.botMode || "all";
  const q = (ui.botQuery || "").trim().toLowerCase();
  return all.filter((b) => {
    if (domain !== "全部" && b.domain !== domain) return false;
    if (mode !== "all" && b.execution_mode !== mode) return false;
    if (q) {
      const hay = [
        b.bot_id,
        b.name,
        b.description,
        b.domain,
        b.soul,
        botCreatorLabel(b),
        ...(b.tags || []),
        b.code_entrypoint || "",
      ]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function botsView() {
  const all = normalizeBotList(ui.bots || []);
  const extraDomains = [...new Set(all.map((b) => b.domain).filter((d) => d && !BOT_DOMAINS.includes(d)))];
  const domainTabs = [...BOT_DOMAINS, ...extraDomains];
  const activity = ui.botActivity?.summary || {
    total: all.length,
    busy: all.filter((b) => b.runtime_stats?.status === "busy").length,
    waiting_acceptance: all.filter((b) => b.runtime_stats?.status === "waiting_acceptance").length,
    idle: all.filter((b) => (b.runtime_stats?.status || "idle") === "idle").length,
  };
  const visible = filteredBots();
  const selected =
    visible.find((b) => b.bot_id === ui.selectedBotId) ||
    all.find((b) => b.bot_id === ui.selectedBotId) ||
    visible[0] ||
    null;
  if (selected && ui.selectedBotId !== selected.bot_id) {
    ui.selectedBotId = selected.bot_id;
  }

  return `<section class="page bots-page">
    <div class="heading">
      <div>
        <h1>Bot 库 <span class="count">${all.length}</span></h1>
        <p class="sub">团队可复用 Bot 目录与大圆桌成员池：统一 20 套卡通头像、透明展示灵魂、逻辑模型与本机绑定、技能、门禁与运行状态。</p>
      </div>
      <div class="actions">
        <button class="plain" data-action="refresh-bots">${icon("refresh")}刷新状态</button>
        <button class="primary" data-action="new-bot">${icon("plus")}新建 Bot</button>
      </div>
    </div>

    ${stats([
      ["可用 Bot 总数", String(activity.total), "内置编排 · 经验固化 · 自定义", "bot"],
      ["正在执行", String(activity.busy), "当前活跃 Run 占用中", "activity"],
      ["等待人工验收", String(activity.waiting_acceptance), "门禁暂停等待审批", "gate"],
      ["空闲待命", String(activity.idle), "可随时加入模板或任务圆桌", "users"],
    ])}

    <div class="filterbar bots-filterbar">
      <div class="search-wrap">${icon("search")}<input type="search" id="find-bot" aria-label="搜索 Bot" placeholder="搜索 Bot 名称、ID、创建人、标签、灵魂或代码入口" value="${esc(ui.botQuery || "")}"></div>
      <div class="pill-group" role="group" aria-label="按业务域筛选">
        ${domainTabs
          .map(
            (d) =>
              `<button type="button" class="filter-pill ${(ui.botDomain || "全部") === d ? "active" : ""}" data-bot-domain="${esc(d)}" aria-pressed="${(ui.botDomain || "全部") === d}">${esc(d)}</button>`,
          )
          .join("")}
      </div>
      <div class="seg" role="group" aria-label="按执行模式筛选">
        <button type="button" data-bot-mode="all" aria-pressed="${(ui.botMode || "all") === "all"}">全部模式</button>
        <button type="button" data-bot-mode="agent" aria-pressed="${ui.botMode === "agent"}">Agent 驱动</button>
        <button type="button" data-bot-mode="code_only" aria-pressed="${ui.botMode === "code_only"}">强代码约束</button>
      </div>
    </div>

    <div class="bots-workbench ${selected ? "has-drawer" : ""}">
      <div class="bots-list" role="list">
        ${
          visible.length
            ? visible.map((b) => renderBotRow(b, selected && b.bot_id === selected.bot_id)).join("")
            : `<div class="await"><h2>没有匹配的 Bot</h2><p>调整筛选条件，或直接创建一个新的团队可复用 Bot。</p><button class="primary" data-action="new-bot">${icon("plus")}新建 Bot</button></div>`
        }
      </div>
      ${selected ? renderBotDrawer(selected) : ""}
    </div>
  </section>`;
}

function renderBotRow(b, isSelected) {
  const rs = b.runtime_stats || {};
  const st = rs.status || "idle";
  const countNum = Number.isInteger(rs.invocation_count) ? rs.invocation_count : 0;
  const gateMode = b.acceptance_gate?.mode || "none";
  const perm = botServerEditPermission(b);
  const creator = botCreatorLabel(b);
  const skillsCount = Array.isArray(b.skills) ? b.skills.length : 0;
  return `<button type="button" role="listitem" class="bot-card ${isSelected ? "is-selected" : ""}" data-bot-select="${esc(b.bot_id)}" aria-pressed="${isSelected}">
    <div class="bot-card-row">
      ${renderBotAvatar(b, 42, "bot-list-avatar")}
      <div class="bot-card-body">
        <div class="bot-card-top">
          <div class="bot-card-title">
            <strong>${esc(b.name)}</strong>
            <code class="bot-id-tag">${esc(b.bot_id)}</code>
            <span class="ver-pill">v${b.version}</span>
            ${botPermissionBadge(perm)}
          </div>
          <span class="regia-dot-badge is-${esc(st)}"><i class="regia-dot"></i>${esc(REGIA_STATUS_LABELS[st] || "空闲")}</span>
        </div>
        <p class="bot-card-desc">${esc(b.soul || b.description || "遵循团队工程契约执行。")}</p>
        <div class="bot-card-meta">
          ${botModeBadge(b.execution_mode)}
          <span class="meta-chip">${esc(b.domain || "通用")}</span>
          <span class="meta-chip">${icon("gate")}${esc(gateModeLabel(gateMode))}</span>
          ${skillsCount ? `<span class="meta-chip">Skills ${skillsCount}</span>` : ""}
          <span class="meta-chip">创建人：${esc(creator)}</span>
          <span class="bot-reuse-count">累计复用 ${countNum} 次</span>
        </div>
      </div>
    </div>
  </button>`;
}

function renderCapabilityChipsHtml(b, perm) {
  const isCode = b.execution_mode === "code_only";
  const gate = b.acceptance_gate || { mode: "none", auto_checks: [] };
  const skills = Array.isArray(b.skills) ? b.skills : [];
  const callable = Array.isArray(b.callable_bots) ? b.callable_bots : [];
  const hasSchema = Boolean(
    Object.keys(b.metrics_schema || {}).length ||
      Object.keys(b.artifacts_schema || {}).length ||
      Object.keys(b.inputs_schema || {}).length ||
      Object.keys(b.outputs_schema || {}).length,
  );
  const refresh = botMemoryRefreshSummary(b);

  const chips = [
    `<span class="bot-cap-chip">${isCode ? "纯代码" : "Agent"}</span>`,
    `<span class="bot-cap-chip">门禁：${esc(gateModeLabel(gate.mode))}</span>`,
  ];
  if (!isCode) {
    if (callable.length) {
      chips.push(`<span class="bot-cap-chip">可调用下级 ${callable.length}</span>`);
    } else if (perm.allowed) {
      chips.push(
        `<button type="button" class="bot-cap-chip is-missing" data-bot-cap-edit="${esc(b.bot_id)}" data-bot-edit-tab="runtime">+ 可补充下级白名单…</button>`,
      );
    }
  }
  if (skills.length) {
    chips.push(`<span class="bot-cap-chip">Skills ${skills.length}</span>`);
  } else if (perm.allowed) {
    chips.push(
      `<button type="button" class="bot-cap-chip is-missing" data-bot-cap-edit="${esc(b.bot_id)}" data-bot-edit-tab="runtime">+ 可补充 Skills…</button>`,
    );
  }
  if (hasSchema) {
    chips.push(`<span class="bot-cap-chip">契约 Schema</span>`);
  }
  if (refresh.enabled) {
    chips.push(`<span class="bot-cap-chip">记忆计划：${esc(refresh.state === "succeeded" ? "正常" : "已配置")}</span>`);
  } else if (perm.allowed) {
    chips.push(
      `<button type="button" class="bot-cap-chip is-missing" data-bot-cap-edit="${esc(b.bot_id)}" data-bot-edit-tab="cognitive">+ 可补充认知与记忆…</button>`,
    );
  }
  if (gate.mode === "none" && perm.allowed) {
    chips.push(
      `<button type="button" class="bot-cap-chip is-missing" data-bot-cap-edit="${esc(b.bot_id)}" data-bot-edit-tab="runtime">+ 可补充验收门禁…</button>`,
    );
  }
  return `<div class="bot-cap-chips" data-bot-capabilities>${chips.join("")}</div>`;
}

function renderBotDrawer(bot) {
  const { view: b, snapshot, snapshots, latestVer } = getActiveBotView(bot);
  const isCode = b.execution_mode === "code_only";
  const gate = b.acceptance_gate || { mode: "none", auto_checks: [] };
  const skills = Array.isArray(b.skills) ? b.skills : [];
  const callable = Array.isArray(b.callable_bots) ? b.callable_bots : [];
  const constraints = b.constraints && typeof b.constraints === "object" ? b.constraints : {};
  const perm = botServerEditPermission(bot, snapshot);
  const creator = botCreatorLabel(b, bot);
  const createdAtText = formatBotTimestamp(b.created_at ?? b.createdAt);
  const refresh = botMemoryRefreshSummary(b);
  const canRefreshMemory = botCanTriggerMemoryRefresh(bot, snapshot);
  const binding = fowResolveLocalProvider(b.runtime, b.execution_mode);
  const joinedRuns = getJoinedRunsForBot(b.bot_id);
  const showDiff = ui.botDiffOpenId === `${b.bot_id}@${b.version}`;

  const editDisabledLabel =
    perm.reason === "historical"
      ? "历史版本只读"
      : perm.reason === "builtin"
        ? "内置只读"
        : perm.reason === "forbidden"
          ? "无编辑权限"
          : "编辑未开放（只读）";

  const readonlyHint =
    perm.reason === "historical"
      ? `当前正在查看历史版本 v${b.version}（最新为 v${latestVer}），历史版本仅支持只读查看。`
      : perm.reason === "builtin"
        ? "系统内置或经验固化 Bot 保持只读，可通过「复制为我的新 Bot」派生自定义版本。"
        : perm.reason === "forbidden"
          ? "仅该 Bot 创建者或授权协作者可发布新版本，当前账号仅可只读查看或复制新建。"
          : perm.reason === "unsupported"
            ? "当前服务端未返回 Bot 版本编辑权限与能力声明，编辑入口已锁定为只读，不会降级调用其他写入接口。"
            : "";

  return `<aside class="bot-drawer" aria-label="Bot 详情">
    <div class="stage-inspector-head bot-drawer-head">
      ${renderBotAvatar(b, 48, "bot-drawer-avatar")}
      <div class="bot-drawer-title-wrap">
        <div class="bot-drawer-title-line">
          <h2>${esc(b.name)}</h2>
          <span class="ver-pill" data-bot-active-version="${b.version}">v${b.version}</span>
          ${botPermissionBadge(perm)}
        </div>
        <div class="bot-drawer-subline">
          <code>${esc(b.bot_id)}</code>
          <span class="meta-chip">${esc(b.domain || "通用")}</span>
          <span class="meta-chip">可见性：${esc({ team: "团队共享", private: "仅自己", public: "公开", builtin: "系统内置" }[b.visibility] || b.visibility || "团队共享")}</span>
        </div>
      </div>
    </div>

    <div class="bot-drawer-actionbar">
      ${
        perm.allowed
          ? `<button type="button" class="primary" data-bot-edit="${esc(b.bot_id)}">${icon("edit")}编辑 Bot / 发布新版本</button>`
          : `<button type="button" disabled data-bot-edit-disabled="${esc(perm.reason)}" title="${esc(readonlyHint)}">${icon("ban")}${esc(editDisabledLabel)}</button>`
      }
      <button type="button" data-bot-clone="${esc(b.bot_id)}">${icon("copy")}复制为我的新 Bot</button>
    </div>

    <div class="stage-inspector-body">
      ${readonlyHint ? `<p class="bot-readonly-hint" data-bot-readonly-hint="${esc(perm.reason)}">${esc(readonlyHint)}</p>` : ""}

      <div>${regiaStatusPill(bot.runtime_stats, true)}</div>

      ${renderCapabilityChipsHtml(b, perm)}

      <div class="bot-creator-card">
        <div class="bot-creator-line">
          <span>创建人：<strong data-bot-creator>${esc(creator)}</strong></span>
          <small data-bot-created-at>${esc(createdAtText)}</small>
        </div>
        ${
          Array.isArray(b.editors) && b.editors.length
            ? `<div class="bot-owner-line">协作者：${esc(b.editors.join("、"))}</div>`
            : ""
        }
        ${
          snapshots.length > 1
            ? `<div class="spread" style="align-items:flex-end">
                <label class="bot-ver-picker" style="flex:1">版本历史（共 ${snapshots.length} 个版本）
                  <select id="bot-version-select" data-bot-ver-id="${esc(b.bot_id)}">
                    ${snapshots
                      .slice()
                      .reverse()
                      .map((s) => {
                        const sAuthor = botCreatorLabel(s, bot);
                        const isLatest = s.version === latestVer;
                        const labelText = `v${s.version}${isLatest ? "（最新）" : "（历史只读）"} · ${sAuthor}`;
                        return choiceOption(String(s.version), labelText, String(b.version));
                      })
                      .join("")}
                  </select>
                </label>
                <button type="button" class="plain" data-bot-diff-toggle="${esc(`${b.bot_id}@${b.version}`)}">${icon("diff")}${showDiff ? "收起对比" : "版本对比"}</button>
              </div>
              ${showDiff ? renderBotVersionDiffHtml(b, snapshots) : ""}`
            : `<div class="bot-owner-line">当前版本：v${b.version}（最新）</div>`
        }
      </div>

      ${
        joinedRuns.length
          ? `<div class="bot-section" data-bot-joined-runs>
              <h3>已加入的任务（${joinedRuns.length}）</h3>
              <div class="bot-invited-runs">
                ${joinedRuns
                  .map(
                    (jr) => `<div class="bot-invited-run-row">
                      <span><b>${esc(jr.title)}</b> <small class="status ${esc(jr.status)}">${esc(statuses[jr.status] || jr.status)}</small></span>
                      <button type="button" class="plain" data-action="open-invited-run" data-work-id="${esc(jr.workId)}">打开圆桌 ${icon("right")}</button>
                    </div>`,
                  )
                  .join("")}
              </div>
            </div>`
          : ""
      }

      <div class="bot-section">
        <h3>灵魂与记忆（Soul &amp; Memory）</h3>
        <p class="stage-rule" data-bot-soul>${esc(b.soul || b.description || "未填写定位描述")}</p>
        <div class="bot-memory-card">
          <div class="bot-kv">
            <span>记忆引用</span>
            <code data-bot-memory-ref>${esc(b.memory_ref || "未配置")}</code>
          </div>
          <div class="bot-kv">
            <span>每日刷新</span>
            <span class="bot-refresh-val ${refresh.enabled ? "is-set" : ""} is-${esc(refresh.state)}" data-bot-refresh-status data-refresh-state="${esc(refresh.state)}">${icon("clock")}${esc(refresh.text)}</span>
          </div>
          ${
            canRefreshMemory
              ? `<div class="bot-refresh-actions">
                  <button type="button" class="plain bot-refresh-trigger-btn" data-action="refresh-bot-memory-${esc(b.bot_id)}" data-bot-refresh-memory="${esc(b.bot_id)}">${icon("refresh")}立即刷新记忆</button>
                </div>`
              : ""
          }
        </div>
        ${renderCognitiveSectionHtml(b, { compact: true, allowReviewActions: true })}
      </div>

      <div class="bot-section">
        <h3>执行模式与运行配置</h3>
        ${
          isCode
            ? `<div class="code-only-banner">
                ${botModeBadge("code_only")}
                <p>此 Bot 为确定性强代码约束执行体，不包含模型与思考强度配置，也不允许动态唤起其他 Bot。</p>
                <div class="bot-kv"><span>代码入口</span><code>${esc(b.code_entrypoint || "未声明")}</code></div>
              </div>`
            : `<div class="agent-runtime-card">
                ${botModeBadge("agent")}
                <dl class="bot-kv-grid">
                  <div><dt>Agent</dt><dd>${esc(b.runtime?.agent || b.agent || "codex")}</dd></div>
                  <div><dt>共享逻辑模型</dt><dd>${esc(b.runtime?.model || b.model || "随任务分配")}</dd></div>
                  <div><dt>思考强度</dt><dd>${esc(b.runtime?.reasoningEffort || b.reasoning_effort || "当前模型未声明思考强度")}</dd></div>
                </dl>
                <div class="provider-cost-disclosure is-compact" data-drawer-local-binding>
                  ${icon(binding.ok ? "check" : "warn")}
                  <span><b>本机绑定：</b>${esc(binding.source)} · ${esc(binding.costNotice)}</span>
                </div>
                <div class="bot-callable-box">
                  <small>受控可唤起 Bot 白名单（callable_bots）</small>
                  ${
                    callable.length
                      ? `<div class="chip-row">${callable.map((cid) => `<span class="meta-chip is-delegate">${icon("send")}${esc(cid)}</span>`).join("")}</div>`
                      : '<small class="muted-inline">未声明下游唤起白名单</small>'
                  }
                </div>
              </div>`
        }
      </div>

      <div class="bot-section">
        <h3>人工验收门禁（Acceptance Gate）</h3>
        <div class="stage-meta-row">
          <span class="meta-chip is-gate">${icon("gate")}${esc(gateModeLabel(gate.mode))}</span>
          ${(gate.auto_checks || []).map((ck) => `<span class="meta-chip">${icon("check")}${esc(ck)}</span>`).join("")}
        </div>
      </div>

      <div class="bot-section">
        <h3>技能与约束（Skills &amp; Constraints）</h3>
        <div data-bot-skills-list>
          ${
            skills.length
              ? skills
                  .map(
                    (sk, idx) =>
                      `<details class="skill" ${idx === 0 ? "open" : ""}><summary>${icon("markdown")}<span>${esc(sk.filename || sk.name || "SKILL.md")}</span><small>v${sk.version || 1}</small></summary><pre>${esc(sk.text || "")}</pre></details>`,
                  )
                  .join("")
              : '<p class="sub" style="margin:0">暂未挂载 Markdown 技能文件。</p>'
          }
        </div>
        ${
          Object.keys(constraints).length
            ? `<details class="skill"><summary>${icon("shield")}<span>约束边界（Constraints）</span></summary><pre data-bot-constraints>${json(constraints)}</pre></details>`
            : ""
        }
      </div>

      ${
        Object.keys(b.metrics_schema || {}).length || Object.keys(b.artifacts_schema || {}).length
          ? `<div class="bot-section">
              <h3>指标与产物契约</h3>
              <div class="stage-meta-row">
                ${b.metrics_schema?.primary ? `<span class="meta-chip">${icon("chart")}主指标：${esc(b.metrics_schema.primary)}</span>` : ""}
                ${(b.artifacts_schema?.outputs || []).map((o) => `<span class="meta-chip">${icon("artifact")}${esc(o)}</span>`).join("")}
              </div>
            </div>`
          : ""
      }
    </div>
    <div class="stage-inspector-foot">
      <button type="button" data-bot-to-template="${esc(b.bot_id)}">${icon("fork")}加入模板编排</button>
      <button type="button" data-bot-invite-run="${esc(b.bot_id)}">${icon("users")}邀请进任务…</button>
    </div>
  </aside>`;
}

/* ---------------------------------------------------------------------------
 * Compact 5x4 Avatar Picker Popover (No orphan row, single auto-assign control)
 * --------------------------------------------------------------------------- */
function renderAvatarPopoverControl(selectedAvatarId, botName = "") {
  const avatars = Array.isArray(window.FOW_AVATARS) ? window.FOW_AVATARS : [];
  const normalized =
    typeof window.normalizeBotAvatarId === "function" ? window.normalizeBotAvatarId(selectedAvatarId) : null;
  const previewTarget = normalized || { name: botName || "新 Bot" };
  return `<div class="bot-avatar-anchor" id="bot-avatar-anchor">
    <input type="hidden" name="avatar" id="bot-avatar-input" value="${esc(normalized || "")}" />
    <button
      type="button"
      class="bot-avatar-trigger"
      id="bot-avatar-trigger"
      data-action="toggle-avatar-popover"
      aria-haspopup="dialog"
      aria-expanded="false"
      aria-controls="bot-avatar-picker"
      title="${esc(normalized ? `当前头像：${normalized}，点击更换` : "自动分配头像，点击更换")}"
    >
      <span id="bot-avatar-preview-slot">${renderBotAvatar(previewTarget, 50, "bot-header-avatar")}</span>
      <span class="bot-avatar-edit-dot" aria-hidden="true">${icon("edit")}</span>
    </button>
    <div
      class="bot-avatar-popover"
      id="bot-avatar-picker"
      role="dialog"
      aria-label="选择 Bot 头像"
      hidden
    >
      <div class="bot-avatar-popover-head">
        <strong>选择头像（20 套离线 SVG）</strong>
        <button
          type="button"
          class="bot-avatar-auto-btn ${!normalized ? "is-selected" : ""}"
          data-avatar-pick=""
          aria-pressed="${!normalized}"
        >自动分配（默认）</button>
      </div>
      <div class="avatar-picker-grid" role="radiogroup" aria-label="离线卡通头像列表">
        ${avatars
          .map((av, idx) => {
            const isSel = normalized === av.id;
            return `<button
              type="button"
              class="avatar-tile ${isSel ? "is-selected" : ""}"
              data-avatar-pick="${esc(av.id)}"
              data-avatar-idx="${idx}"
              role="radio"
              aria-checked="${isSel}"
              title="${esc(av.label)} (${esc(av.id)})"
            >
              ${renderBotAvatar(av.id, 34, "avatar-tile-avatar")}
              <span>${esc(av.label)}</span>
            </button>`;
          })
          .join("")}
      </div>
    </div>
  </div>`;
}

function setAvatarPopoverOpen(open) {
  const popover = document.getElementById("bot-avatar-picker");
  const trigger = document.getElementById("bot-avatar-trigger");
  if (!popover || !trigger) return;
  popover.hidden = !open;
  trigger.setAttribute("aria-expanded", String(Boolean(open)));
  if (open) {
    const selected = popover.querySelector(".avatar-tile.is-selected") || popover.querySelector(".avatar-tile");
    selected?.focus({ preventScroll: true });
  } else {
    trigger.focus({ preventScroll: true });
  }
}

/* ---------------------------------------------------------------------------
 * Skills, Constraints KV, Callable Chips & Draft Persistence Helpers
 * --------------------------------------------------------------------------- */
function renderSkillRowHtml(skill = {}, index = 0) {
  const filename = skill.filename || `skill-${index + 1}.md`;
  const version = Number.isInteger(Number(skill.version)) && Number(skill.version) > 0 ? Number(skill.version) : 1;
  const text = skill.text || "";
  return `<div class="skill-edit-row" data-skill-row>
    <div class="skill-edit-head">
      <input type="text" data-skill-field="filename" value="${esc(filename)}" placeholder="SKILL.md" maxlength="80" aria-label="技能文件名" />
      <input type="number" data-skill-field="version" value="${version}" min="1" max="999" aria-label="技能版本" />
      <button type="button" class="plain skill-del-btn" data-remove-skill="1" aria-label="删除技能">删除</button>
    </div>
    <textarea data-skill-field="text" rows="2" maxlength="4000" placeholder="输入 Markdown 技能正文（留空将被忽略）" aria-label="技能正文">${esc(text)}</textarea>
  </div>`;
}

function renderConstraintKvRowHtml(k = "", v = "") {
  const valStr = typeof v === "string" ? v : JSON.stringify(v);
  return `<div class="bot-kv-row" data-kv-row>
    <input type="text" data-kv-key value="${esc(k)}" placeholder="键名，如 maxHeads" aria-label="约束键名" />
    <input type="text" data-kv-val value="${esc(valStr ?? "")}" placeholder="值，如 32 或 true" aria-label="约束值" />
    <button type="button" class="plain skill-del-btn" data-kv-remove="1" aria-label="删除约束">删除</button>
  </div>`;
}

function botDraftStorageKey(isEdit, botId) {
  return isEdit && botId ? `fow.botDraft.edit.${botId}` : "fow.botDraft.create";
}

function loadLocalBotDraft(isEdit, botId) {
  try {
    const raw = localStorage.getItem(botDraftStorageKey(isEdit, botId));
    return raw ? JSON.parse(raw) : null;
  } catch (_) {
    return null;
  }
}

function clearLocalBotDraft(isEdit, botId) {
  try {
    localStorage.removeItem(botDraftStorageKey(isEdit, botId));
  } catch (_) {}
}

/* ---------------------------------------------------------------------------
 * 3-Tab Bot Form Builder (Compact Identity Header + Basic / Runtime / Cognitive)
 * --------------------------------------------------------------------------- */
function buildBotFormHtml({ isEdit, initial, existingBots, activeTab = "basic" }) {
  const mode = initial.execution_mode === "code_only" ? "code_only" : "agent";
  const rawDomain = String(initial.domain || "通用").trim() || "通用";
  const isCustomDomain = !PRESET_DOMAINS.includes(rawDomain);
  const visibility = initial.visibility || "team";
  const gateMode = initial.acceptance_gate?.mode || "none";
  const autoChecks = Array.isArray(initial.acceptance_gate?.auto_checks)
    ? initial.acceptance_gate.auto_checks.join(", ")
    : "";
  const callableList = Array.isArray(initial.callable_bots) ? [...initial.callable_bots] : [];
  const callableSet = new Set(callableList);
  const refreshTime = initial.memory_refresh_time ?? initial.memoryRefreshTime ?? "";
  const refreshEnabled = Boolean(refreshTime);
  const browserTz = defaultBotTimezone();
  const refreshTz = initial.memory_refresh_timezone ?? initial.memoryRefreshTimezone ?? browserTz;
  const tzOptions = [...new Set([browserTz, refreshTz, ...COMMON_TIMEZONES].filter(Boolean))];
  const skills = Array.isArray(initial.skills) && initial.skills.length ? initial.skills : [];
  const constraintsObj =
    initial.constraints && typeof initial.constraints === "object" && !Array.isArray(initial.constraints)
      ? initial.constraints
      : {};
  const constraintsJson = Object.keys(constraintsObj).length ? JSON.stringify(constraintsObj, null, 2) : "{}";
  const formId = isEdit ? "bot-editor-form" : "create-bot-form";
  const selectableBots = (existingBots || []).filter((b) => !isEdit || b.bot_id !== initial.bot_id);
  const soulParsed = parseSoulSlots(initial.soul || "");
  const soulMode = soulParsed.parseable ? "slots" : "free";
  const logicalAgent = initial.runtime?.agent || initial.agent || "codex";
  const logicalModel = initial.runtime?.model || initial.model || "";
  const logicalEffort = initial.runtime?.reasoningEffort || initial.reasoning_effort || "";
  const localModels = [
    ...new Set((ui.providers || []).flatMap((p) => (Array.isArray(p.models) ? p.models : []))),
  ];
  const binding = fowResolveLocalProvider(
    { agent: logicalAgent, model: logicalModel, reasoningEffort: logicalEffort },
    mode,
  );
  const tagsStr = Array.isArray(initial.tags) ? initial.tags.join(", ") : "";
  const editorsArr = Array.isArray(initial.editors) ? initial.editors : [];
  const editorsStr = editorsArr.join(", ");
  const savedDraft = loadLocalBotDraft(isEdit, initial.bot_id);
  const refreshSummary = isEdit ? botMemoryRefreshSummary(initial) : null;
  const canRefreshNow = isEdit && botCanTriggerMemoryRefresh(initial);

  const schemaSummaryBits = [];
  if (initial.metrics_schema && Object.keys(initial.metrics_schema).length)
    schemaSummaryBits.push(`metrics_schema: ${Object.keys(initial.metrics_schema).join(", ")}`);
  if (initial.artifacts_schema && Object.keys(initial.artifacts_schema).length)
    schemaSummaryBits.push(`artifacts_schema: ${Object.keys(initial.artifacts_schema).join(", ")}`);
  if (initial.inputs_schema && Object.keys(initial.inputs_schema).length)
    schemaSummaryBits.push(`inputs_schema: ${Object.keys(initial.inputs_schema).join(", ")}`);
  if (initial.outputs_schema && Object.keys(initial.outputs_schema).length)
    schemaSummaryBits.push(`outputs_schema: ${Object.keys(initial.outputs_schema).join(", ")}`);

  return `<form id="${formId}" class="bot-create-form" data-bot-active-tab="${esc(activeTab)}" ${isEdit ? `data-edit-bot-id="${esc(initial.bot_id)}" data-base-version="${Number(initial.latest_version ?? initial.version ?? 1)}" data-orig-editors="${esc(editorsStr)}"` : ""}>
    ${
      savedDraft
        ? `<div class="bot-draft-banner" id="bot-draft-banner">
            <span><strong>本地草稿（未发布）</strong> · 保存于 ${esc(formatBotTimestamp(savedDraft.savedAt))}</span>
            <div class="actions">
              <button type="button" data-action="restore-bot-draft">恢复草稿</button>
              <button type="button" class="plain" data-action="discard-bot-draft">丢弃</button>
            </div>
          </div>`
        : ""
    }
    ${
      !isEdit && selectableBots.length
        ? `<div class="bot-quickstart-bar">
            <span>起步方式：</span>
            <select id="bot-clone-source-select" aria-label="从空白或现有 Bot 起步">
              <option value="">从空白开始</option>
              ${selectableBots.map((b) => `<option value="${esc(b.bot_id)}">从现有 Bot 复制：${esc(b.name)} (v${b.version})</option>`).join("")}
            </select>
          </div>`
        : ""
    }

    <!-- Compact 1-row Identity Header (~56px) -->
    <div class="bot-id-header">
      ${renderAvatarPopoverControl(initial.avatar ?? initial.avatar_id ?? initial.avatarId ?? null, initial.name || "")}
      <div class="bot-id-name-wrap">
        <input name="name" maxlength="80" value="${esc(initial.name || "")}" placeholder="Bot 名称，例如：Roofline 瓶颈分析 Bot" aria-label="Bot 名称" required>
      </div>
      <div class="bot-mode-seg" role="group" aria-label="执行模式切换">
        <button type="button" data-bot-mode-toggle="agent" aria-pressed="${mode === "agent"}">${icon("bot")}Agent</button>
        <button type="button" data-bot-mode-toggle="code_only" aria-pressed="${mode === "code_only"}">${icon("code")}纯代码</button>
      </div>
      <select name="execution_mode" id="bot-form-mode" hidden aria-hidden="true">
        <option value="agent" ${mode === "agent" ? "selected" : ""}>agent</option>
        <option value="code_only" ${mode === "code_only" ? "selected" : ""}>code_only</option>
      </select>
    </div>

    <!-- 3 Clean Tabs -->
    <nav class="bot-modal-tabs" role="tablist" aria-label="Bot 配置分区">
      <button type="button" role="tab" class="${activeTab === "basic" ? "active" : ""}" aria-selected="${activeTab === "basic"}" data-bot-tab="basic">1. 基础与身份</button>
      <button type="button" role="tab" class="${activeTab === "runtime" ? "active" : ""}" aria-selected="${activeTab === "runtime"}" data-bot-tab="runtime">2. 运行与能力</button>
      <button type="button" role="tab" class="${activeTab === "cognitive" ? "active" : ""}" aria-selected="${activeTab === "cognitive"}" data-bot-tab="cognitive">3. 认知与高级</button>
    </nav>

    <!-- TAB 1: 基础与身份 (can create a Bot directly from first viewport) -->
    <section class="bot-tab-panel" data-bot-panel="basic" ${activeTab === "basic" ? "" : "hidden"}>
      <div class="pair">
        <label class="bot-domain-combo">业务域
          <select name="domain" id="bot-domain-select">
            ${PRESET_DOMAINS.map((d) => choiceOption(d, d, isCustomDomain ? "__custom__" : rawDomain)).join("")}
            <option value="__custom__" ${isCustomDomain ? "selected" : ""}>自定义业务域…</option>
          </select>
          <input name="domain_custom" id="bot-domain-custom" maxlength="48" value="${esc(isCustomDomain ? rawDomain : "")}" placeholder="输入自定义业务域名称" ${isCustomDomain ? "" : "hidden"}>
        </label>
        <label>可见性
          <select name="visibility">
            ${[
              ["team", "团队共享"],
              ["private", "仅自己"],
              ["public", "公开"],
            ]
              .map(([val, lbl]) => choiceOption(val, lbl, visibility))
              .join("")}
          </select>
        </label>
      </div>

      <label>简短描述（可选）
        <input name="description" maxlength="240" value="${esc(initial.description || "")}" placeholder="一句话说明适用场景与输出价值">
      </label>

      <!-- Single-String Soul with Guided 3-Slot Editor + Verbatim Legacy Preservation -->
      <div class="bot-soul-box" id="bot-soul-box" data-soul-mode="${soulMode}">
        <div class="bot-soul-head">
          <label for="bot-soul-textarea">灵魂与原则（Soul · 单字符串存储）</label>
          <div class="seg" role="group" aria-label="灵魂编辑视图">
            <button type="button" data-soul-mode="slots" aria-pressed="${soulMode === "slots"}">三槽位引导</button>
            <button type="button" data-soul-mode="free" aria-pressed="${soulMode === "free"}">自由文本</button>
          </div>
        </div>
        ${
          !soulParsed.parseable
            ? `<p class="bot-soul-legacy-note">检测到自由格式灵魂原文，已完整保留在自由文本区，不会自动改写。</p>`
            : ""
        }
        <div class="bot-soul-slots" id="bot-soul-slots" ${soulMode === "slots" ? "" : "hidden"}>
          <label class="bot-soul-slot"><span>职责</span><input type="text" data-soul-slot="duty" value="${esc(soulParsed.duty)}" placeholder="例如：负责定位 TPU Roofline 带宽与计算瓶颈"></label>
          <label class="bot-soul-slot"><span>边界</span><input type="text" data-soul-slot="boundary" value="${esc(soulParsed.boundary)}" placeholder="例如：只给诊断与候选配置，不直接改写生产分支"></label>
          <label class="bot-soul-slot"><span>取舍</span><input type="text" data-soul-slot="tradeoff" value="${esc(soulParsed.tradeoff)}" placeholder="例如：优先保证数值精度与复测可复现，再追求峰值速度"></label>
        </div>
        <textarea id="bot-soul-textarea" name="soul" rows="3" maxlength="2000" placeholder="描述 Bot 的职责定位、工程边界和取舍原则" ${soulMode === "slots" ? "hidden" : ""}>${esc(initial.soul || "")}</textarea>
      </div>

      <label>协作者账号（editors，逗号分隔，可选；仅创建者可修改权限名单）
        <input name="editors_text" value="${esc(editorsStr)}" placeholder="例如：alice, bob">
      </label>
    </section>

    <!-- TAB 2: 运行与能力 (Agent Logical vs Local Binding OR code_only) -->
    <section class="bot-tab-panel" data-bot-panel="runtime" ${activeTab === "runtime" ? "" : "hidden"}>
      <div id="bot-form-agent-fields" ${mode === "code_only" ? "hidden" : ""}>
        <div class="bot-runtime-split">
          <div class="bot-logical-card">
            <div class="bot-card-eyebrow">
              <span>${icon("bot")} 共享逻辑模型与能力要求（写入共享 Bot 版本）</span>
              <span class="meta-chip">不含本机私有绑定</span>
            </div>
            <div class="targets">
              <label>Agent 框架
                <input name="runtime_agent" list="bot-agent-presets" value="${esc(logicalAgent)}" placeholder="codex">
                <datalist id="bot-agent-presets">
                  <option value="codex"></option>
                  <option value="claude"></option>
                  <option value="gemini"></option>
                </datalist>
              </label>
              <label>逻辑模型名（可选）
                <input name="runtime_model" id="bot-logical-model" list="bot-local-models-list" value="${esc(logicalModel)}" placeholder="留空表示随任务分配">
                <datalist id="bot-local-models-list">
                  ${localModels.map((m) => `<option value="${esc(m)}"></option>`).join("")}
                </datalist>
              </label>
              <label>思考强度要求
                <select name="runtime_effort" id="bot-logical-effort">
                  <option value="" ${!logicalEffort ? "selected" : ""}>当前模型未声明思考强度</option>
                  ${["low", "medium", "high", "xhigh"].map((ef) => choiceOption(ef, ef, logicalEffort)).join("")}
                </select>
              </label>
            </div>
          </div>

          <div class="bot-binding-card" id="bot-local-binding-preview">
            <div class="bot-card-eyebrow">
              <span>${icon("shield")} 本机执行绑定预览与费用提示（仅本机生效，不写入共享版本）</span>
              <button type="button" class="plain" data-action="open-settings-models">模型连接设置 ${icon("right")}</button>
            </div>
            <div class="bot-binding-line" id="bot-binding-body">
              <span>${icon(binding.ok ? "check" : "warn")} <b>${esc(binding.source)}</b> · ${esc(binding.costNotice)}</span>
            </div>
          </div>
        </div>

        <!-- Searchable Chip Multi-Select for callable_bots -->
        <div class="bot-callable-picker" id="bot-callable-picker">
          <div class="spread">
            <label for="bot-callable-search" style="margin:0">受控可唤起 Bot 白名单（callable_bots）</label>
            <small id="bot-callable-count">已选 ${callableList.length} 个</small>
          </div>
          <div class="bot-callable-chips" id="bot-callable-chips">
            ${
              callableList.length
                ? callableList
                    .map((cid) => {
                      const found = selectableBots.find((x) => x.bot_id === cid);
                      return `<span class="bot-callable-chip" data-picked-bot="${esc(cid)}">${esc(found ? found.name : cid)}<button type="button" data-callable-remove="${esc(cid)}" aria-label="移除 ${esc(cid)}">×</button></span>`;
                    })
                    .join("")
                : '<small class="muted-inline">尚未选择下级可唤起 Bot</small>'
            }
          </div>
          <input type="search" id="bot-callable-search" placeholder="搜索可唤起 Bot 名称或 ID…" style="margin:0">
          <div class="bot-callable-list" id="bot-callable-list" role="listbox" aria-multiselectable="true">
            ${selectableBots
              .map((b) => {
                const picked = callableSet.has(b.bot_id);
                return `<button type="button" class="bot-callable-option ${picked ? "is-picked" : ""}" data-callable-toggle="${esc(b.bot_id)}" data-callable-hay="${esc(`${b.name} ${b.bot_id} ${b.domain}`.toLowerCase())}" aria-selected="${picked}">
                  <span>${esc(b.name)} <code>${esc(b.bot_id)}</code></span>
                  <small>${picked ? "✓ 已选" : "+ 选择"}</small>
                </button>`;
              })
              .join("")}
          </div>
          <input type="hidden" name="callable_bots_json" id="bot-callable-hidden" value="${esc(JSON.stringify(callableList))}">
        </div>
      </div>

      <div id="bot-form-code-fields" ${mode === "code_only" ? "" : "hidden"}>
        <div class="code-only-banner" style="margin-bottom:10px">
          ${botModeBadge("code_only")}
          <p>纯代码模式自动隐藏 Agent 模型与下级唤起配置，仅通过确定性代码入口执行，不消耗本机模型额度。</p>
        </div>
        <label>代码入口（code_entrypoint，必填）
          <input name="code_entrypoint" id="bot-code-entrypoint" value="${esc(initial.code_entrypoint || "")}" placeholder="例如：fow.packed.metrics:evaluate_roofline">
        </label>
      </div>

      <div class="pair">
        <label>人工验收门禁
          <select name="gate_mode">
            ${Object.entries(GATE_MODE_LABELS)
              .map(([k, v]) => choiceOption(k, v, gateMode))
              .join("")}
          </select>
        </label>
        <label>门禁自动检查项（逗号分隔）
          <input name="auto_checks" value="${esc(autoChecks)}" placeholder="例如：precision, code_constraints">
        </label>
      </div>

      <div class="bot-skills-editor">
        <div class="spread">
          <span class="field-title">Markdown 技能（Skills）</span>
          <button type="button" class="plain" data-action="add-bot-skill">${icon("plus")}添加技能</button>
        </div>
        <div id="bot-skills-rows">
          ${skills.map((sk, idx) => renderSkillRowHtml(sk, idx)).join("")}
        </div>
      </div>
    </section>

    <!-- TAB 3: 认知与高级 -->
    <section class="bot-tab-panel" data-bot-panel="cognitive" ${activeTab === "cognitive" ? "" : "hidden"}>
      ${renderCognitiveSectionHtml(initial)}

      <div class="bot-memory-editor">
        <div class="spread" style="margin-bottom:6px">
          <strong>${icon("clock")} 记忆引用与定时刷新（memory_ref &amp; memory_refresh_*）</strong>
          ${
            canRefreshNow
              ? `<button type="button" class="plain bot-refresh-trigger-btn" data-action="refresh-bot-memory-${esc(initial.bot_id)}" data-bot-refresh-memory="${esc(initial.bot_id)}">${icon("refresh")}立即刷新记忆</button>`
              : ""
          }
        </div>
        ${
          refreshSummary
            ? `<p class="bot-refresh-hint" style="margin:0 0 8px">当前运行状态：<span class="bot-refresh-val ${refreshSummary.enabled ? "is-set" : ""} is-${esc(refreshSummary.state)}">${esc(refreshSummary.text)}</span></p>`
            : ""
        }
        <label>记忆引用（memory_ref，可选）
          <input name="memory_ref" value="${esc(initial.memory_ref || "")}" placeholder="例如：memory://pallas/roofline">
        </label>
        <label class="bot-refresh-toggle">
          <input type="checkbox" id="bot-refresh-enabled" name="memory_refresh_enabled" ${refreshEnabled ? "checked" : ""}>
          <span>启用每日定时记忆刷新计划</span>
        </label>
        <div id="bot-refresh-fields" ${refreshEnabled ? "" : "hidden"}>
          <div class="pair" style="margin-top:8px">
            <label>每日刷新时间（HH:MM）
              <div class="time-preset-row">
                <input type="time" id="bot-refresh-time" name="memory_refresh_time" value="${esc(refreshTime || "21:30")}">
                <div class="time-presets">
                  ${REFRESH_TIME_PRESETS.map((t) => `<button type="button" class="plain" data-time-preset="${t}">${t}</button>`).join("")}
                </div>
              </div>
            </label>
            <label>时区（IANA Timezone）
              <input type="text" id="bot-refresh-timezone" name="memory_refresh_timezone" list="bot-tz-list" value="${esc(refreshTz)}" placeholder="Asia/Shanghai">
              <datalist id="bot-tz-list">
                ${tzOptions.map((tz) => `<option value="${esc(tz)}"></option>`).join("")}
              </datalist>
            </label>
          </div>
          <p class="bot-refresh-hint">定时记忆刷新按后端调度真实执行并回传回执；若当前环境未接通调度器，页面会诚实显示未接通状态。</p>
        </div>
      </div>

      <details class="bot-advanced-details" id="bot-advanced-details">
        <summary>${icon("sliders")} 高级配置（Bot ID · 标签 · 契约摘要 · 约束边界）</summary>
        <div class="pair" style="margin-top:10px">
          ${
            isEdit
              ? `<label>Bot ID（只读 · 基于 v${Number(initial.latest_version ?? initial.version ?? 1)} 发布）<input name="bot_id" value="${esc(initial.bot_id)}" readonly></label>`
              : `<label>Bot ID（可选，留空自动生成）<input name="bot_id" maxlength="48" value="${esc(initial.bot_id || "")}" placeholder="例如：roofline-analyst"></label>`
          }
          <label>标签（tags，逗号分隔）<input name="tags_text" value="${esc(tagsStr)}" placeholder="例如：PallasKernels, Agent"></label>
        </div>
        ${
          schemaSummaryBits.length
            ? `<p class="bot-refresh-hint" style="margin:0 0 8px">既有 Schema 契约（原样保留）：<code>${esc(schemaSummaryBits.join(" | "))}</code></p>`
            : ""
        }
        <div class="spread" style="margin:6px 0">
          <label style="margin:0">约束边界（Constraints）</label>
          <div class="seg" role="group" aria-label="约束编辑方式">
            <button type="button" data-constraints-mode="kv" aria-pressed="true">键值助手</button>
            <button type="button" data-constraints-mode="json" aria-pressed="false">JSON 原文</button>
          </div>
        </div>
        <div id="bot-constraints-kv">
          <div id="bot-kv-rows">
            ${
              Object.keys(constraintsObj).length
                ? Object.entries(constraintsObj)
                    .map(([k, v]) => renderConstraintKvRowHtml(k, v))
                    .join("")
                : ""
            }
          </div>
          <button type="button" class="plain" data-action="add-constraint-kv" style="margin-bottom:8px">${icon("plus")}添加约束项</button>
        </div>
        <textarea id="bot-constraints-json" name="constraints_json" rows="3" maxlength="4000" hidden>${esc(constraintsJson)}</textarea>
      </details>
    </section>

    <!-- Non-Destructive Local Preflight Preview Container -->
    <div id="bot-dryrun-slot" hidden></div>
  </form>`;
}

function switchBotModalTab(form, tabKey) {
  if (!form || !tabKey) return;
  form.dataset.botActiveTab = tabKey;
  form.querySelectorAll("[data-bot-tab]").forEach((btnEl) => {
    const active = btnEl.dataset.botTab === tabKey;
    btnEl.classList.toggle("active", active);
    btnEl.setAttribute("aria-selected", String(active));
  });
  form.querySelectorAll("[data-bot-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.botPanel !== tabKey;
  });
}

function syncConstraintsKvToJson(form) {
  const rows = [...form.querySelectorAll("[data-kv-row]")];
  const obj = {};
  for (const row of rows) {
    const k = String(row.querySelector("[data-kv-key]")?.value || "").trim();
    const rawV = String(row.querySelector("[data-kv-val]")?.value || "").trim();
    if (!k) continue;
    if (rawV === "true") obj[k] = true;
    else if (rawV === "false") obj[k] = false;
    else if (rawV !== "" && !Number.isNaN(Number(rawV))) obj[k] = Number(rawV);
    else obj[k] = rawV;
  }
  const ta = form.querySelector("#bot-constraints-json");
  if (ta) ta.value = JSON.stringify(obj, null, 2);
}

function syncConstraintsJsonToKv(form) {
  const ta = form.querySelector("#bot-constraints-json");
  const container = form.querySelector("#bot-kv-rows");
  if (!ta || !container) return;
  try {
    const parsed = JSON.parse(ta.value.trim() || "{}");
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      container.innerHTML = Object.entries(parsed)
        .map(([k, v]) => renderConstraintKvRowHtml(k, v))
        .join("");
    }
  } catch (_) {}
}

function refreshLocalBindingPreview(form) {
  const body = form.querySelector("#bot-binding-body");
  if (!body) return;
  const mode = form.querySelector("#bot-form-mode")?.value || "agent";
  const agent = form.querySelector('[name="runtime_agent"]')?.value?.trim() || "codex";
  const model = form.querySelector('[name="runtime_model"]')?.value?.trim() || "";
  const effort = form.querySelector('[name="runtime_effort"]')?.value || "";
  const b = fowResolveLocalProvider({ agent, model, reasoningEffort: effort }, mode);
  body.innerHTML = `<span>${icon(b.ok ? "check" : "warn")} <b>${esc(b.source)}</b> · ${esc(b.costNotice)}</span>`;
}

function syncCallableUi(form, list) {
  const hidden = form.querySelector("#bot-callable-hidden");
  const chips = form.querySelector("#bot-callable-chips");
  const countEl = form.querySelector("#bot-callable-count");
  const set = new Set(list);
  if (hidden) hidden.value = JSON.stringify([...set]);
  if (countEl) countEl.textContent = `已选 ${set.size} 个`;
  const allBots = normalizeBotList(ui.bots || []);
  if (chips) {
    chips.innerHTML = set.size
      ? [...set]
          .map((cid) => {
            const found = allBots.find((x) => x.bot_id === cid);
            return `<span class="bot-callable-chip" data-picked-bot="${esc(cid)}">${esc(found ? found.name : cid)}<button type="button" data-callable-remove="${esc(cid)}" aria-label="移除 ${esc(cid)}">×</button></span>`;
          })
          .join("")
      : '<small class="muted-inline">尚未选择下级可唤起 Bot</small>';
  }
  form.querySelectorAll("[data-callable-toggle]").forEach((btnEl) => {
    const picked = set.has(btnEl.dataset.callableToggle);
    btnEl.classList.toggle("is-picked", picked);
    btnEl.setAttribute("aria-selected", String(picked));
    const sm = btnEl.querySelector("small");
    if (sm) sm.textContent = picked ? "✓ 已选" : "+ 选择";
  });
}

function hydrateBotFormModal(form, initial) {
  const modeSel = form.querySelector("#bot-form-mode");
  const syncMode = (nextMode) => {
    if (modeSel && nextMode) modeSel.value = nextMode;
    const isCode = (modeSel?.value || "agent") === "code_only";
    form.querySelectorAll("[data-bot-mode-toggle]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.botModeToggle === (isCode ? "code_only" : "agent")));
    });
    const agentBox = form.querySelector("#bot-form-agent-fields");
    const codeBox = form.querySelector("#bot-form-code-fields");
    if (agentBox) agentBox.hidden = isCode;
    if (codeBox) codeBox.hidden = !isCode;
    refreshLocalBindingPreview(form);
  };
  form.querySelectorAll("[data-bot-mode-toggle]").forEach((b) => {
    b.addEventListener("click", () => syncMode(b.dataset.botModeToggle));
  });
  syncMode(modeSel?.value || "agent");

  // Domain combo custom toggle
  const domainSel = form.querySelector("#bot-domain-select");
  const domainCustom = form.querySelector("#bot-domain-custom");
  if (domainSel && domainCustom) {
    domainSel.addEventListener("change", () => {
      const isCustom = domainSel.value === "__custom__";
      domainCustom.hidden = !isCustom;
      if (isCustom) domainCustom.focus();
    });
  }

  // Single-string Soul 3-slot live sync
  const syncSlotsToTextarea = () => {
    const box = form.querySelector("#bot-soul-box");
    if (!box || box.dataset.soulMode !== "slots") return;
    const duty = form.querySelector('[data-soul-slot="duty"]')?.value || "";
    const boundary = form.querySelector('[data-soul-slot="boundary"]')?.value || "";
    const tradeoff = form.querySelector('[data-soul-slot="tradeoff"]')?.value || "";
    const ta = form.querySelector("#bot-soul-textarea");
    if (ta) ta.value = composeSoulSlots(duty, boundary, tradeoff);
  };
  form.querySelectorAll("[data-soul-slot]").forEach((inp) => {
    inp.addEventListener("input", syncSlotsToTextarea);
  });

  // Live update local binding preview when logical model or agent changes
  form.querySelector("#bot-logical-model")?.addEventListener("input", () => refreshLocalBindingPreview(form));
  form.querySelector('[name="runtime_agent"]')?.addEventListener("input", () => refreshLocalBindingPreview(form));

  // Search filter for callable_bots chips
  const callableSearch = form.querySelector("#bot-callable-search");
  if (callableSearch) {
    callableSearch.addEventListener("input", () => {
      const q = callableSearch.value.trim().toLowerCase();
      form.querySelectorAll("[data-callable-toggle]").forEach((btnEl) => {
        const hay = btnEl.dataset.callableHay || "";
        btnEl.hidden = Boolean(q && !hay.includes(q));
      });
    });
  }

  // Refresh schedule toggle
  const refreshToggle = form.querySelector("#bot-refresh-enabled");
  const refreshFields = form.querySelector("#bot-refresh-fields");
  if (refreshToggle && refreshFields) {
    refreshToggle.onchange = () => {
      refreshFields.hidden = !refreshToggle.checked;
      const tzInput = form.querySelector("#bot-refresh-timezone");
      if (refreshToggle.checked && tzInput && !tzInput.value.trim()) {
        tzInput.value = defaultBotTimezone();
      }
    };
  }

  // Constraints KV live sync
  const kvRows = form.querySelector("#bot-kv-rows");
  if (kvRows) {
    kvRows.addEventListener("input", () => syncConstraintsKvToJson(form));
  }

  // Clone-from-existing dropdown on Create modal
  const cloneSelect = form.querySelector("#bot-clone-source-select");
  if (cloneSelect) {
    cloneSelect.addEventListener("change", () => {
      const bid = cloneSelect.value;
      if (!bid) {
        openCreateBotModal(null);
        return;
      }
      const found = normalizeBotList(ui.bots || []).find((b) => b.bot_id === bid);
      if (found) {
        const { view } = getActiveBotView(found);
        openCreateBotModal(view);
      }
    });
  }

  // Update avatar auto preview when name changes (if avatar is auto)
  form.querySelector('input[name="name"]')?.addEventListener("input", (e) => {
    const avVal = form.querySelector("#bot-avatar-input")?.value || "";
    if (!avVal) {
      const slot = form.querySelector("#bot-avatar-preview-slot");
      if (slot) slot.innerHTML = renderBotAvatar({ name: e.target.value || "新 Bot" }, 50, "bot-header-avatar");
    }
  });
}

function collectBotFormPayload(form, { isEdit }) {
  const failOnTab = (tabKey, selector, msg) => {
    switchBotModalTab(form, tabKey);
    if (tabKey === "cognitive") {
      const adv = form.querySelector("#bot-advanced-details");
      if (adv && selector?.includes("constraints")) adv.open = true;
    }
    setTimeout(() => form.querySelector(selector)?.focus(), 20);
    throw new Error(msg);
  };

  // Ensure KV mode syncs to constraints_json before collecting
  const kvWrap = form.querySelector("#bot-constraints-kv");
  if (kvWrap && !kvWrap.hidden) {
    syncConstraintsKvToJson(form);
  }

  const f = new FormData(form);
  const name = String(f.get("name") || "").trim();
  if (!name) failOnTab("basic", 'input[name="name"]', "Bot 名称不能为空。");

  const mode = String(f.get("execution_mode") || "agent");
  const rawAvatar = String(f.get("avatar") || "").trim();
  const avatarId =
    rawAvatar && typeof window.normalizeBotAvatarId === "function"
      ? window.normalizeBotAvatarId(rawAvatar)
      : null;
  if (rawAvatar && !avatarId) {
    failOnTab("basic", "#bot-avatar-trigger", "头像 ID 无效，请选择 avatar-01 至 avatar-20 或使用自动分配。");
  }

  let domainVal = String(f.get("domain") || "通用").trim();
  if (domainVal === "__custom__") {
    domainVal = String(f.get("domain_custom") || "").trim();
    if (!domainVal) failOnTab("basic", "#bot-domain-custom", "选择自定义业务域时请填写业务域名称。");
  }

  const refreshEnabled = Boolean(form.querySelector("#bot-refresh-enabled")?.checked);
  let memoryRefreshTime = null;
  let memoryRefreshTimezone = null;
  if (refreshEnabled) {
    const tVal = String(f.get("memory_refresh_time") || "").trim();
    if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(tVal)) {
      failOnTab("cognitive", "#bot-refresh-time", "每日刷新时间必须为 HH:MM 格式（例如 21:30）。");
    }
    const tzVal = String(f.get("memory_refresh_timezone") || "").trim();
    if (!tzVal) {
      failOnTab("cognitive", "#bot-refresh-timezone", "启用每日刷新时必须填写 IANA 时区（例如 Asia/Shanghai）。");
    }
    memoryRefreshTime = tVal;
    memoryRefreshTimezone = tzVal;
  }

  const skillRows = [...form.querySelectorAll("[data-skill-row]")];
  const skills = [];
  for (let i = 0; i < skillRows.length; i += 1) {
    const row = skillRows[i];
    const filename = String(row.querySelector('[data-skill-field="filename"]')?.value || "").trim();
    const verNum = Number(row.querySelector('[data-skill-field="version"]')?.value || 1);
    const text = String(row.querySelector('[data-skill-field="text"]')?.value || "").trim();
    if (!filename && !text) continue;
    skills.push({
      filename: filename || `skill-${i + 1}.md`,
      version: Number.isInteger(verNum) && verNum > 0 ? verNum : 1,
      text,
    });
  }

  const constraintsRaw = String(f.get("constraints_json") || "").trim() || "{}";
  let constraints;
  try {
    constraints = JSON.parse(constraintsRaw);
  } catch (_) {
    failOnTab("cognitive", "#bot-constraints-json", "约束边界（Constraints）必须为合法的 JSON 对象。");
  }
  if (!constraints || typeof constraints !== "object" || Array.isArray(constraints)) {
    failOnTab("cognitive", "#bot-constraints-json", "约束边界（Constraints）必须为 JSON 对象（例如 {}）。");
  }

  const autoChecksRaw = String(f.get("auto_checks") || "").trim();
  const autoChecks = autoChecksRaw
    ? autoChecksRaw
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean)
    : [];

  const tagsRaw = String(f.get("tags_text") || "").trim();
  const tags = tagsRaw
    ? tagsRaw
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean)
    : undefined;

  const payload = {
    name,
    domain: domainVal,
    visibility: String(f.get("visibility") || "team"),
    description: String(f.get("description") || "").trim(),
    execution_mode: mode,
    avatar: avatarId,
    soul: String(f.get("soul") || "").trim(),
    memory_ref: String(f.get("memory_ref") || "").trim() || null,
    memory_refresh_time: memoryRefreshTime,
    memory_refresh_timezone: memoryRefreshTimezone,
    skills,
    constraints,
    acceptance_gate: {
      mode: String(f.get("gate_mode") || "none"),
      auto_checks: autoChecks,
    },
  };

  if (tags) payload.tags = tags;

  const editorsRaw = String(f.get("editors_text") || "").trim();
  const origEditors = form.dataset.origEditors ?? "";
  if (!isEdit && editorsRaw) {
    payload.editors = editorsRaw
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
  } else if (isEdit && editorsRaw !== origEditors) {
    payload.editors = editorsRaw
      ? editorsRaw
          .split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean)
      : [];
  }

  if (!isEdit) {
    const customId = String(f.get("bot_id") || "").trim();
    if (customId) payload.bot_id = customId;
  }

  if (mode === "code_only") {
    const ep = String(f.get("code_entrypoint") || "").trim();
    if (!ep) failOnTab("runtime", "#bot-code-entrypoint", "强代码约束 Bot 必须填写代码入口（code_entrypoint）。");
    payload.code_entrypoint = ep;
    payload.runtime = null;
    payload.callable_bots = [];
  } else {
    // STRICT contract: NEVER write personal local binding / agentSource / local paths into shared Bot version!
    const agentName = String(f.get("runtime_agent") || "").trim() || "codex";
    const logicalModel = String(f.get("runtime_model") || "").trim() || null;
    const logicalEffort = String(f.get("runtime_effort") || "").trim() || null;
    payload.runtime = {
      agent: agentName,
      agentSource: null,
      model: logicalModel,
      reasoningEffort: logicalEffort,
    };
    payload.code_entrypoint = null;
    let callable = [];
    try {
      callable = JSON.parse(String(f.get("callable_bots_json") || "[]"));
    } catch (_) {
      callable = [];
    }
    payload.callable_bots = Array.isArray(callable) ? callable : [];
  }

  return payload;
}

/* ---------------------------------------------------------------------------
 * Non-Destructive Local Preflight ("试用一次 / 本地预检")
 * Strictly NO external/paid calls, NO credentials/local paths/localRef shown!
 * --------------------------------------------------------------------------- */
function runBotLocalPreflight(form) {
  const slot = form.querySelector("#bot-dryrun-slot");
  if (!slot) return;
  const f = new FormData(form);
  const mode = String(f.get("execution_mode") || "agent");
  const name = String(f.get("name") || "").trim() || "未命名 Bot";
  const visibility = String(f.get("visibility") || "team");
  const gateMode = String(f.get("gate_mode") || "none");
  const ep = String(f.get("code_entrypoint") || "").trim();
  const agentName = String(f.get("runtime_agent") || "").trim() || "codex";
  const logicalModel = String(f.get("runtime_model") || "").trim();
  const logicalEffort = String(f.get("runtime_effort") || "").trim();
  let callable = [];
  try {
    callable = JSON.parse(String(f.get("callable_bots_json") || "[]"));
  } catch (_) {}

  let result;
  if (mode === "code_only") {
    result = ep
      ? {
          ok: true,
          code: "preflight_code_ready",
          source: "本地确定性代码入口",
          model: "无（纯代码）",
          category: "代码入口",
          note: `入口 ${ep} 已声明，不调用任何 LLM 或外部付费接口。`,
        }
      : {
          ok: false,
          code: "missing_code_entrypoint",
          source: "未声明代码入口",
          model: "无（纯代码）",
          category: "代码入口",
          note: "缺少必填字段 code_entrypoint，保存前请在「运行与能力」填写。",
        };
  } else {
    const b = fowResolveLocalProvider(
      { agent: agentName, model: logicalModel, reasoningEffort: logicalEffort },
      "agent",
    );
    result = {
      ok: b.ok,
      code: b.code,
      source: b.source,
      model: b.model || "随任务分配",
      category: b.category,
      note: b.costNotice,
    };
  }

  slot.hidden = false;
  slot.innerHTML = `<section class="bot-dryrun-panel ${result.ok ? "" : "is-warn"}" data-bot-dryrun-result data-preflight-ok="${result.ok}">
    <div class="spread">
      <strong>${result.ok ? "✓ 本地预检通过" : `⚠ 本地预检发现问题（${esc(result.category)}）`}</strong>
      <span class="meta-chip">预检 ≠ 试运行 · 不调用任何外部/付费服务</span>
    </div>
    <dl class="bot-dryrun-dl">
      <div><dt>状态码（code）</dt><dd><code>${esc(result.code)}</code> · ok=${result.ok ? "true" : "false"}</dd></div>
      <div><dt>来源（source）</dt><dd>${esc(result.source)}</dd></div>
      <div><dt>模型（model）</dt><dd>${esc(result.model)}</dd></div>
      <div><dt>权限与门禁</dt><dd>可见性 ${esc(visibility)} · 门禁 ${esc(gateModeLabel(gateMode))} · 可唤起下级 ${mode === "code_only" ? 0 : callable.length} 个</dd></div>
    </dl>
    <p style="margin:0">${esc(name)}：${esc(result.note)}</p>
  </section>`;
  slot.scrollIntoView({ behavior: window.fowFeedback?.prefersReducedMotion?.() ? "auto" : "smooth", block: "nearest" });
}

function buildBotModalActions(isEdit) {
  return `<div class="bot-modal-footer">
    <div class="bot-modal-footer-left">
      <button type="button" class="plain" data-action="save-bot-draft">${icon("file")}保存草稿</button>
      <button type="button" class="plain" data-action="bot-dry-run">${icon("eye")}试用一次（本地预检）</button>
    </div>
    <div class="bot-modal-footer-right">
      ${btn("close", "取消")}
      ${isEdit ? btn("submit-edit-bot", "发布新版本", "check", "primary") : btn("submit-new-bot", "创建 Bot", "check", "primary")}
    </div>
  </div>`;
}

function openCreateBotModal(cloneFrom = null, initialTab = "basic") {
  const existingBots = normalizeBotList(ui.bots || []);
  const initial = cloneFrom
    ? {
        ...cloneFrom,
        bot_id: "",
        name: `${cloneFrom.name}（副本）`.slice(0, 80),
      }
    : {
        domain: "通用",
        visibility: "team",
        execution_mode: "agent",
        avatar: null,
        skills: [],
        constraints: {},
        acceptance_gate: { mode: "none", auto_checks: [] },
      };

  modal(
    cloneFrom ? `复制为新 Bot · ${cloneFrom.name}` : "新建可复用 Bot",
    buildBotFormHtml({ isEdit: false, initial, existingBots, activeTab: initialTab }),
    buildBotModalActions(false),
  );
  const form = $("#create-bot-form");
  if (form) hydrateBotFormModal(form, initial);
}

function openEditBotModal(botId, initialTab = "basic") {
  const all = normalizeBotList(ui.bots || []);
  const bot = all.find((b) => b.bot_id === botId);
  if (!bot) return;
  const { view, snapshot } = getActiveBotView(bot);
  const perm = botServerEditPermission(bot, snapshot);
  if (!perm.allowed) {
    throw new Error("当前 Bot 处于只读状态，仅最新版本的有权限创建者可编辑。");
  }
  modal(
    `编辑 Bot · ${view.name}（基于 v${view.version} 发布新版本）`,
    buildBotFormHtml({ isEdit: true, initial: view, existingBots: all, activeTab: initialTab }),
    buildBotModalActions(true),
  );
  const form = $("#bot-editor-form");
  if (form) hydrateBotFormModal(form, view);
}

async function submitCreateBot() {
  const form = $("#create-bot-form");
  if (!form) return;
  const payload = collectBotFormPayload(form, { isEdit: false });
  const res = await api("/bots", payload);
  clearLocalBotDraft(false, null);
  await loadBotsData();
  const createdBot = res?.bot || res;
  if (createdBot?.bot_id) {
    ui.selectedBotId = createdBot.bot_id;
    ui.selectedBotVersions = ui.selectedBotVersions || {};
    ui.selectedBotVersions[createdBot.bot_id] = Number(createdBot.version || 1);
  }
  dialog.close();
  render();
  window.fowFeedback?.toast({
    variant: "ok",
    message: `已创建 Bot「${createdBot?.name || payload.name}」`,
  });
}

async function submitEditBot() {
  const form = $("#bot-editor-form");
  if (!form) return;
  const botId = form.dataset.editBotId;
  const baseVersion = Number(form.dataset.baseVersion);
  const all = normalizeBotList(ui.bots || []);
  const bot = all.find((b) => b.bot_id === botId);
  if (!bot) throw new Error("未找到目标 Bot，请刷新后重试。");
  const { snapshot } = getActiveBotView(bot);
  const perm = botServerEditPermission(bot, snapshot);
  if (!perm.allowed) {
    throw new Error("当前 Bot 为只读状态，无法提交编辑。");
  }

  const payload = collectBotFormPayload(form, { isEdit: true });
  payload.base_version = baseVersion;

  let res;
  try {
    res = await api(`/bots/${encodeURIComponent(botId)}/versions`, payload);
  } catch (err) {
    if (err.status === 403) {
      throw Object.assign(new Error("无编辑权限：仅该 Bot 创建者或协作者可发布新版本。"), {
        status: 403,
        source: err.source || (ui.team ? "hub" : "task"),
        upstreamStatus: err.upstreamStatus,
      });
    }
    if (err.status === 409) {
      throw Object.assign(new Error("版本冲突，请刷新后重试（已保留你当前的表单修改）。"), {
        status: 409,
        source: err.source || "task",
        upstreamStatus: err.upstreamStatus,
      });
    }
    throw err;
  }

  clearLocalBotDraft(true, botId);
  const updatedBot = res?.bot || res;
  await loadBotsData().catch(() => {});
  if (updatedBot?.bot_id) {
    ui.selectedBotId = updatedBot.bot_id;
    ui.selectedBotVersions = ui.selectedBotVersions || {};
    ui.selectedBotVersions[updatedBot.bot_id] = Number(
      updatedBot.latest_version ?? updatedBot.version ?? baseVersion + 1,
    );
  }
  dialog.close();
  render();
  window.fowFeedback?.toast({
    variant: "ok",
    message: `已发布「${updatedBot?.name || payload.name}」v${updatedBot?.version || baseVersion + 1}`,
  });
}

/* ---------------------------------------------------------------------------
 * Invite to Roundtable Flow (Strict Non-Optimistic, Duplicate Idempotent,
 * Preserves Input on Error, Visible Toast + window.openTaskRoundtable)
 * --------------------------------------------------------------------------- */
function openInviteBotToRunModal(botId) {
  const bot = normalizeBotList(ui.bots || []).find((b) => b.bot_id === botId);
  if (!bot) return;
  const candidates = ui.works.filter((w) => !w.teamRecord);
  const joinedSet = new Set(getJoinedRunsForBot(botId).map((x) => x.workId));
  const defaultTarget = candidates.find((w) => !joinedSet.has(w.work_id)) || candidates[0] || null;

  const listHtml = candidates
    .map((w) => {
      const isJoined = joinedSet.has(w.work_id);
      const memberCount = ui.runLive?.[w.work_id]?.roundtable?.length ?? null;
      return `<div class="invite-task-row ${isJoined ? "is-joined" : ""}" data-invite-task-row="${esc(w.work_id)}">
        <div class="invite-task-row-info">
          <strong>${esc(w.title)}</strong>
          <small>${esc(statuses[w.status] || w.status)}${memberCount != null ? ` · 圆桌 ${memberCount} 席` : ""}</small>
        </div>
        ${
          isJoined
            ? `<span class="meta-chip" data-already-invited="${esc(w.work_id)}">✓ 已在圆桌</span><button type="button" class="plain" data-action="open-invited-run" data-work-id="${esc(w.work_id)}">查看圆桌</button>`
            : `<span class="meta-chip">可邀请</span>`
        }
      </div>`;
    })
    .join("");

  modal(
    `邀请「${bot.name}」加入任务圆桌`,
    `<div class="invite-disclosure">${icon("users")}<span>加入圆桌后作为协作/评审席位存在，不会自动启动执行，也不会静默修改模板。</span></div>` +
      (candidates.length
        ? `<div class="invite-task-list" aria-label="可用任务列表">${listHtml}</div>
           <label>选择目标任务
             <select id="invite-target-run">
               ${candidates
                 .map((w) =>
                   choiceOption(
                     w.work_id,
                     `${w.title} · ${statuses[w.status] || w.status}${joinedSet.has(w.work_id) ? "（已在圆桌）" : ""}`,
                     defaultTarget?.work_id,
                   ),
                 )
                 .join("")}
             </select>
           </label>
           <label>邀请说明（可选）<input id="invite-reason" maxlength="200" placeholder="例如：补充 Roofline 归因分析或评审"></label>`
        : `<div class="await" data-invite-empty>
            <h3>当前工作区暂无可邀请的任务</h3>
            <p>请先创建一个任务，再将「${esc(bot.name)}」加入该任务的大圆桌协作。</p>
          </div>`),
    candidates.length
      ? btn("close", "取消") +
          `<button type="button" class="primary" data-action="confirm-bot-invite" data-bot-id="${esc(bot.bot_id)}">${icon("users")}确认邀请</button>`
      : btn("close", "关闭") +
          `<button type="button" class="primary" data-action="invite-new-task">${icon("plus")}新建任务</button>`,
  );
  dialog.dataset.inviteRequestId = `inv_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

async function submitBotInviteToRun(botId) {
  const targetId = $("#invite-target-run")?.value;
  const reasonText = ($("#invite-reason")?.value || "").trim();
  if (!targetId) throw new Error("请选择目标任务。");
  const bot = normalizeBotList(ui.bots || []).find((b) => b.bot_id === botId);
  const work = (ui.works || []).find((w) => w.work_id === targetId);
  const requestId =
    dialog.dataset.inviteRequestId || `inv_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  dialog.dataset.inviteRequestId = requestId;

  let res;
  try {
    res = await api(`/runs/${encodeURIComponent(targetId)}/roundtable/invite`, {
      botId,
      reason: reasonText,
      requestId,
    });
  } catch (err) {
    // Strictly NEVER close modal or clear input on failure!
    let msg = err.message;
    if (err.status === 404 && /bot/i.test(msg)) {
      msg = `团队 Bot 尚未同步至任务服务或目标不存在：${err.message}`;
    } else if (err.status === 404) {
      msg = `目标任务或 Bot 未找到（HTTP 404）：${err.message}`;
    } else if (err.status === 403) {
      msg = `无权限邀请至该任务圆桌（HTTP 403）：${err.message}`;
    }
    const enriched = Object.assign(new Error(msg), {
      status: err.status,
      path: err.path || `/runs/${targetId}/roundtable/invite`,
      source: err.source || (err.status === 404 && ui.team ? "hub" : null),
      upstreamStatus: err.upstreamStatus,
    });
    showError(enriched, {
      toastKey: "invite-error",
      retryAction: "retry-bot-invite",
      retryAttrs: `data-bot-id="${esc(botId)}"`,
      title: "邀请加入圆桌失败",
    });
    return;
  }

  window.fowFeedback?.dismissByKey?.("invite-error");
  delete dialog.dataset.inviteRequestId;

  // Parse persisted backend receipt ({ duplicate, receiptId, requestId, member })
  const receiptDuplicate = Boolean(res?.duplicate === true || res?.already_invited === true);
  const receiptMember = res?.member && typeof res.member === "object" ? res.member : null;
  const resolvedBotId = receiptMember?.botId || receiptMember?.bot_id || botId;

  // Only after receiving persisted backend receipt!
  ui.invitedRunsByBot = ui.invitedRunsByBot || {};
  if (!(ui.invitedRunsByBot[resolvedBotId] instanceof Set)) {
    ui.invitedRunsByBot[resolvedBotId] = new Set(
      Array.isArray(ui.invitedRunsByBot[resolvedBotId]) ? ui.invitedRunsByBot[resolvedBotId] : [],
    );
  }
  ui.invitedRunsByBot[resolvedBotId].add(targetId);

  // Authoritatively refresh roundtable (GET /runs/{id}/roundtable?after=&limit=100, safe fallback to fetchRunEvents)
  await Promise.all([
    api(`/runs/${encodeURIComponent(targetId)}/roundtable?after=&limit=100`)
      .then((rtRes) => {
        const list = rtRes?.members || rtRes?.roundtable || rtRes?.items;
        if (typeof ensureRunLiveState === "function" && Array.isArray(list)) {
          ensureRunLiveState(targetId).roundtable = list;
        }
      })
      .catch(() => (typeof fetchRunEvents === "function" ? fetchRunEvents(targetId, true).catch(() => {}) : null)),
    loadBotsData().catch(() => {}),
  ]);

  if (dialog.open) dialog.close();
  render();

  const botName = bot?.name || resolvedBotId;
  const workTitle = work?.title || targetId;
  window.fowFeedback?.toast({
    variant: "ok",
    message: receiptDuplicate
      ? `「${botName}」已在「${workTitle}」圆桌（未重复添加）`
      : `已将「${botName}」加入「${workTitle}」圆桌`,
    action: {
      label: "打开任务圆桌",
      onClick: () => openTaskRoundtableSafe(targetId),
    },
  });
}

/* ---------------------------------------------------------------------------
 * Manual Memory Refresh (Strictly Non-Optimistic, Re-Queries Authoritative State)
 * --------------------------------------------------------------------------- */
async function triggerBotMemoryRefresh(botId) {
  const all = normalizeBotList(ui.bots || []);
  let bot = all.find((b) => b.bot_id === botId) || null;
  let snapshot = null;
  if (bot) {
    snapshot = getActiveBotView(bot).snapshot;
  } else if (Array.isArray(ui.botActivity?.bots)) {
    bot = ui.botActivity.bots.find((b) => b.bot_id === botId) || null;
  }
  if (!bot || !botCanTriggerMemoryRefresh(bot, snapshot)) {
    throw new Error("当前 Bot 未接通自动刷新或无权限触发记忆刷新。");
  }
  try {
    await api(`/bots/${encodeURIComponent(botId)}/memory/refresh`, {});
  } catch (err) {
    if (err.status === 403) {
      throw Object.assign(new Error("无权限触发记忆刷新"), { status: 403, source: err.source });
    }
    if (err.status === 409) {
      throw Object.assign(new Error("记忆正在刷新中，请稍候"), { status: 409, source: err.source });
    }
    if (err.status === 501 || err.status === 503) {
      throw Object.assign(new Error("自动刷新服务暂不可用"), { status: err.status, source: err.source });
    }
    throw err;
  }
  // Strictly re-query server-persisted state; never fabricate last_refreshed_at client-side.
  await loadBotsData();
  render();
  window.fowFeedback?.toast({
    variant: "ok",
    message: `已同步「${bot.name || botId}」的最新记忆刷新回执。`,
  });
}
window.triggerBotMemoryRefresh = triggerBotMemoryRefresh;

/* ---------------------------------------------------------------------------
 * Action Dispatcher & Popover / Keyboard Handlers
 * --------------------------------------------------------------------------- */
async function handleBotLibraryAction(el) {
  const d = el.dataset;
  if (d.botRefreshMemory) {
    await triggerBotMemoryRefresh(d.botRefreshMemory);
    return true;
  }
  if (d.action === "submit-cognitive-review") {
    await submitCognitiveReviewAction(d.botId, d.botVersion);
    return true;
  }
  if (d.action === "approve-cognitive-review") {
    await decideCognitiveReviewAction("approve", d.reviewId, d.botId, d.botVersion);
    return true;
  }
  if (d.action === "revoke-cognitive-review") {
    await decideCognitiveReviewAction("revoke", d.reviewId, d.botId, d.botVersion);
    return true;
  }
  if (d.action === "refresh-cognitive-reviews") {
    await loadBotCognitiveState(d.botId, d.botVersion, { force: true, rerender: true });
    return true;
  }
  if (d.botInviteRun) {
    openInviteBotToRunModal(d.botInviteRun);
    return true;
  }
  if (d.action === "confirm-bot-invite" || d.action === "retry-bot-invite") {
    await submitBotInviteToRun(d.botId);
    return true;
  }
  if (d.action === "invite-new-task") {
    if (dialog.open) dialog.close();
    ui.providers = (await api("/models")).providers;
    navigate("new");
    return true;
  }
  if (d.action === "open-invited-run") {
    if (dialog.open) dialog.close();
    await openTaskRoundtableSafe(d.workId);
    return true;
  }
  if (d.action === "open-settings-models") {
    if (dialog.open) dialog.close();
    ui.providers = (await api("/models")).providers;
    navigate("settings");
    return true;
  }
  if (d.botEdit || d.botCapEdit) {
    openEditBotModal(d.botEdit || d.botCapEdit, d.botEditTab || "basic");
    return true;
  }
  if (d.botClone) {
    const bot = normalizeBotList(ui.bots || []).find((b) => b.bot_id === d.botClone);
    if (bot) {
      const { view } = getActiveBotView(bot);
      openCreateBotModal(view);
    }
    return true;
  }
  if (d.botDiffToggle) {
    ui.botDiffOpenId = ui.botDiffOpenId === d.botDiffToggle ? null : d.botDiffToggle;
    render();
    return true;
  }
  if (d.botTab) {
    const form = el.closest("form");
    if (form) switchBotModalTab(form, d.botTab);
    return true;
  }
  if (d.action === "toggle-avatar-popover") {
    const popover = document.getElementById("bot-avatar-picker");
    if (popover) setAvatarPopoverOpen(popover.hidden);
    return true;
  }
  if (d.action === "submit-edit-bot") {
    await submitEditBot();
    return true;
  }
  if (d.action === "bot-dry-run") {
    const form = $("#create-bot-form") || $("#bot-editor-form");
    if (form) runBotLocalPreflight(form);
    return true;
  }
  if (d.action === "save-bot-draft") {
    const form = $("#create-bot-form") || $("#bot-editor-form");
    if (!form) return true;
    const isEdit = form.id === "bot-editor-form";
    const botId = form.dataset.editBotId || null;
    const f = new FormData(form);
    const snapshot = {
      savedAt: new Date().toISOString(),
      name: String(f.get("name") || ""),
      domain: f.get("domain") === "__custom__" ? String(f.get("domain_custom") || "通用") : String(f.get("domain") || "通用"),
      visibility: String(f.get("visibility") || "team"),
      description: String(f.get("description") || ""),
      execution_mode: String(f.get("execution_mode") || "agent"),
      avatar: String(f.get("avatar") || "") || null,
      soul: String(f.get("soul") || ""),
      memory_ref: String(f.get("memory_ref") || ""),
      code_entrypoint: String(f.get("code_entrypoint") || ""),
      runtime: {
        agent: String(f.get("runtime_agent") || "codex"),
        model: String(f.get("runtime_model") || ""),
        reasoningEffort: String(f.get("runtime_effort") || ""),
      },
    };
    const key = botDraftStorageKey(isEdit, botId);
    const persistDraft = () => localStorage.setItem(key, JSON.stringify(snapshot));
    if (window.fowFeedback?.runOptimistic) {
      await window.fowFeedback.runOptimistic({
        apply: () => {},
        commit: persistDraft,
        errorTitle: "保存本地草稿失败",
      });
    } else {
      persistDraft();
    }
    window.fowFeedback?.toast({
      variant: "info",
      message: "已保存本地草稿（未发布至正式版本）。",
    });
    return true;
  }
  if (d.action === "restore-bot-draft") {
    const form = $("#create-bot-form") || $("#bot-editor-form");
    if (!form) return true;
    const isEdit = form.id === "bot-editor-form";
    const botId = form.dataset.editBotId || null;
    const draft = loadLocalBotDraft(isEdit, botId);
    if (draft) {
      if (isEdit) {
        const all = normalizeBotList(ui.bots || []);
        const bot = all.find((b) => b.bot_id === botId);
        if (bot) {
          const { view } = getActiveBotView(bot);
          modal(
            `编辑 Bot · ${draft.name || view.name}（已恢复本地草稿）`,
            buildBotFormHtml({ isEdit: true, initial: { ...view, ...draft }, existingBots: all }),
            buildBotModalActions(true),
          );
          const nextForm = $("#bot-editor-form");
          if (nextForm) hydrateBotFormModal(nextForm, { ...view, ...draft });
        }
      } else {
        openCreateBotModal({ ...draft, name: draft.name || "" });
      }
      $("#bot-draft-banner")?.remove();
      window.fowFeedback?.toast({ variant: "ok", message: "已恢复本地草稿内容。" });
    }
    return true;
  }
  if (d.action === "discard-bot-draft") {
    const form = $("#create-bot-form") || $("#bot-editor-form");
    if (form) {
      clearLocalBotDraft(form.id === "bot-editor-form", form.dataset.editBotId || null);
      $("#bot-draft-banner")?.remove();
      window.fowFeedback?.toast({ variant: "info", message: "已丢弃本地草稿。" });
    }
    return true;
  }
  if (d.soulMode) {
    const box = el.closest("#bot-soul-box");
    const form = el.closest("form");
    if (box && form) {
      const targetMode = d.soulMode;
      const ta = form.querySelector("#bot-soul-textarea");
      const slotsEl = form.querySelector("#bot-soul-slots");
      if (targetMode === "slots" && ta) {
        const parsed = parseSoulSlots(ta.value);
        if (parsed.parseable) {
          form.querySelector('[data-soul-slot="duty"]').value = parsed.duty;
          form.querySelector('[data-soul-slot="boundary"]').value = parsed.boundary;
          form.querySelector('[data-soul-slot="tradeoff"]').value = parsed.tradeoff;
        } else {
          // Preserve legacy text verbatim by placing it in duty only if user explicitly opts in, or warn.
          window.fowFeedback?.toast({
            variant: "warn",
            message: "当前灵魂为自由格式原文，建议在「自由文本」编辑以原样保留内容。",
          });
          return true;
        }
      }
      box.dataset.soulMode = targetMode;
      if (slotsEl) slotsEl.hidden = targetMode !== "slots";
      if (ta) ta.hidden = targetMode === "slots";
      box.querySelectorAll("[data-soul-mode]").forEach((btnEl) => {
        btnEl.setAttribute("aria-pressed", String(btnEl.dataset.soulMode === targetMode));
      });
    }
    return true;
  }
  if (d.constraintsMode) {
    const form = el.closest("form");
    if (form) {
      const kvWrap = form.querySelector("#bot-constraints-kv");
      const ta = form.querySelector("#bot-constraints-json");
      if (d.constraintsMode === "json") {
        syncConstraintsKvToJson(form);
        if (kvWrap) kvWrap.hidden = true;
        if (ta) ta.hidden = false;
      } else {
        syncConstraintsJsonToKv(form);
        if (kvWrap) kvWrap.hidden = false;
        if (ta) ta.hidden = true;
      }
      form.querySelectorAll("[data-constraints-mode]").forEach((btnEl) => {
        btnEl.setAttribute("aria-pressed", String(btnEl.dataset.constraintsMode === d.constraintsMode));
      });
    }
    return true;
  }
  if (d.action === "add-constraint-kv") {
    const container = $("#bot-kv-rows");
    if (container) {
      const tpl = document.createElement("template");
      tpl.innerHTML = renderConstraintKvRowHtml("", "");
      container.appendChild(tpl.content.firstElementChild);
      container.lastElementChild?.querySelector("[data-kv-key]")?.focus();
    }
    return true;
  }
  if (d.kvRemove != null) {
    const form = el.closest("form");
    el.closest("[data-kv-row]")?.remove();
    if (form) syncConstraintsKvToJson(form);
    return true;
  }
  if (d.callableToggle) {
    const form = el.closest("form");
    if (form) {
      const hidden = form.querySelector("#bot-callable-hidden");
      let cur = [];
      try {
        cur = JSON.parse(hidden?.value || "[]");
      } catch (_) {}
      const set = new Set(cur);
      if (set.has(d.callableToggle)) set.delete(d.callableToggle);
      else set.add(d.callableToggle);
      syncCallableUi(form, [...set]);
    }
    return true;
  }
  if (d.callableRemove) {
    const form = el.closest("form");
    if (form) {
      const hidden = form.querySelector("#bot-callable-hidden");
      let cur = [];
      try {
        cur = JSON.parse(hidden?.value || "[]");
      } catch (_) {}
      syncCallableUi(
        form,
        cur.filter((x) => x !== d.callableRemove),
      );
    }
    return true;
  }
  if (d.avatarPick !== undefined) {
    const anchor = el.closest("#bot-avatar-anchor");
    if (anchor) {
      const val = d.avatarPick || "";
      const input = anchor.querySelector("#bot-avatar-input");
      if (input) input.value = val;
      anchor.querySelectorAll(".avatar-tile").forEach((tile) => {
        const active = (tile.dataset.avatarPick || "") === val;
        tile.classList.toggle("is-selected", active);
        tile.setAttribute("aria-checked", String(active));
      });
      const autoBtn = anchor.querySelector(".bot-avatar-auto-btn");
      if (autoBtn) {
        autoBtn.classList.toggle("is-selected", !val);
        autoBtn.setAttribute("aria-pressed", String(!val));
      }
      const slot = anchor.querySelector("#bot-avatar-preview-slot");
      const nameVal = anchor.closest("form")?.querySelector('input[name="name"]')?.value || "新 Bot";
      if (slot) {
        slot.innerHTML = renderBotAvatar(val || { name: nameVal }, 50, "bot-header-avatar");
      }
      setAvatarPopoverOpen(false);
    }
    return true;
  }
  if (d.timePreset) {
    const form = el.closest("form");
    const timeInput = form?.querySelector("#bot-refresh-time");
    if (timeInput) timeInput.value = d.timePreset;
    return true;
  }
  if (d.action === "add-bot-skill") {
    const container = $("#bot-skills-rows");
    if (container) {
      const count = container.querySelectorAll("[data-skill-row]").length;
      const tpl = document.createElement("template");
      tpl.innerHTML = renderSkillRowHtml({ filename: `skill-${count + 1}.md`, version: 1, text: "" }, count);
      container.appendChild(tpl.content.firstElementChild);
      container.lastElementChild?.querySelector('[data-skill-field="filename"]')?.focus();
    }
    return true;
  }
  if (d.removeSkill != null) {
    el.closest("[data-skill-row]")?.remove();
    return true;
  }
  return false;
}
window.handleBotLibraryAction = handleBotLibraryAction;

// Close avatar popover on outside click
document.addEventListener("mousedown", (event) => {
  const popover = document.getElementById("bot-avatar-picker");
  if (!popover || popover.hidden) return;
  const anchor = document.getElementById("bot-avatar-anchor");
  if (anchor && !anchor.contains(event.target)) {
    setAvatarPopoverOpen(false);
  }
});

// Keyboard navigation inside 5x4 Avatar Popover & Esc closes ONLY popover (not parent modal!)
document.addEventListener(
  "keydown",
  (event) => {
    const popover = document.getElementById("bot-avatar-picker");
    if (!popover || popover.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      setAvatarPopoverOpen(false);
      return;
    }
    const tile = event.target?.closest?.(".avatar-tile[data-avatar-idx]");
    if (!tile || !popover.contains(tile)) return;
    const tiles = [...popover.querySelectorAll(".avatar-tile[data-avatar-idx]")];
    const idx = Number(tile.dataset.avatarIdx);
    const cols = window.matchMedia("(max-width: 680px)").matches ? 4 : 5;
    let next = null;
    if (event.key === "ArrowRight") next = (idx + 1) % tiles.length;
    else if (event.key === "ArrowLeft") next = (idx - 1 + tiles.length) % tiles.length;
    else if (event.key === "ArrowDown") next = (idx + cols) % tiles.length;
    else if (event.key === "ArrowUp") next = (idx - cols + tiles.length) % tiles.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = tiles.length - 1;
    else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      tile.click();
      return;
    }
    if (next != null && tiles[next]) {
      event.preventDefault();
      tiles[next].focus();
    }
  },
  true,
);

// Prevent native <dialog> Escape cancel from closing parent Bot modal when avatar popover is open
const botDialogEl = document.getElementById("dialog");
if (botDialogEl) {
  botDialogEl.addEventListener("cancel", (event) => {
    const popover = document.getElementById("bot-avatar-picker");
    if (popover && !popover.hidden) {
      event.preventDefault();
      setAvatarPopoverOpen(false);
    }
  });
}

// Preserve typed cognitive review form draft on input
document.addEventListener("input", (e) => {
  const formBox = e.target?.closest?.("#cognitive-review-form");
  if (!formBox) return;
  ui.cogDraft = {
    botId: formBox.dataset.cogFormBot || "",
    runId: String(document.getElementById("cog-run-id")?.value || ""),
    condition: String(document.getElementById("cog-obs-condition")?.value || ""),
    action: String(document.getElementById("cog-obs-action")?.value || ""),
    evidence: String(document.getElementById("cog-obs-evidence")?.value || ""),
  };
});

document.addEventListener("change", (e) => {
  if (e.target && e.target.id === "bot-version-select") {
    const botId = e.target.dataset.botVerId;
    const ver = Number(e.target.value);
    if (botId && Number.isFinite(ver)) {
      ui.selectedBotVersions = ui.selectedBotVersions || {};
      ui.selectedBotVersions[botId] = ver;
      render();
    }
  }
});

async function loadBotsData() {
  const [botsRes, actRes] = await Promise.all([api("/bots"), api("/bots/activity")]);
  ui.botCapabilities = botsRes?.capabilities || null;
  const normalized = normalizeBotList(botsRes?.bots || []);
  ui.bots = normalized;
  ui.botsLoaded = true;
  if (actRes && Array.isArray(actRes.bots)) {
    const byId = new Map(normalized.map((b) => [b.bot_id, b]));
    actRes.bots = actRes.bots.map((item) => {
      const full = byId.get(item.bot_id);
      if (!full) return item;
      return {
        ...item,
        avatar: item.avatar ?? full.avatar ?? null,
        soul: item.soul ?? full.soul,
        description: item.description ?? full.description,
        memory_ref: item.memory_ref ?? full.memory_ref,
        memory_refresh_time: item.memory_refresh_time ?? full.memory_refresh_time,
        memory_refresh_timezone: item.memory_refresh_timezone ?? full.memory_refresh_timezone,
        memory_refresh_enabled_runtime:
          item.memory_refresh_enabled_runtime !== undefined
            ? item.memory_refresh_enabled_runtime
            : full.memory_refresh_enabled_runtime,
        memory_refresh_status:
          item.memory_refresh_status !== undefined
            ? item.memory_refresh_status
            : full.memory_refresh_status,
        last_refreshed_at:
          item.last_refreshed_at !== undefined
            ? item.last_refreshed_at
            : full.last_refreshed_at,
        next_refresh_at:
          item.next_refresh_at !== undefined
            ? item.next_refresh_at
            : full.next_refresh_at,
        last_refresh_error:
          item.last_refresh_error !== undefined
            ? item.last_refresh_error
            : full.last_refresh_error,
        last_refresh_entry_count:
          item.last_refresh_entry_count !== undefined
            ? item.last_refresh_entry_count
            : full.last_refresh_entry_count,
        can_refresh_memory:
          item.can_refresh_memory != null
            ? item.can_refresh_memory
            : full.can_refresh_memory,
        created_by: item.created_by ?? full.created_by,
        created_at: item.created_at ?? full.created_at,
        can_edit: item.can_edit != null ? item.can_edit : full.can_edit,
        editable: item.editable != null ? item.editable : full.editable,
        source: item.source ?? full.source,
      };
    });
  }
  ui.botActivity = actRes;
}
