"use strict";
/* Independent Reusable Bot Library (大圆桌目录), Avatar Integration & Formal Version Edit UI */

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
  const snap = snaps.find((s) => s.version === pickedVer) || snaps.find((s) => s.version === latestVer) || snaps[snaps.length - 1];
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
        <p class="sub">团队可复用 Bot 目录与大圆桌成员池：统一 20 套卡通头像、透明展示灵魂、记忆刷新计划、技能、约束、版本历史与运行状态。</p>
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
        ${BOT_DOMAINS.map(
          (d) =>
            `<button type="button" class="filter-pill ${(ui.botDomain || "全部") === d ? "active" : ""}" data-bot-domain="${esc(d)}" aria-pressed="${(ui.botDomain || "全部") === d}">${esc(d)}</button>`,
        ).join("")}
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
          <span class="meta-chip">创建人：${esc(creator)}</span>
          <span class="bot-reuse-count">累计复用 ${countNum} 次</span>
        </div>
      </div>
    </div>
  </button>`;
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
          ? "仅该 Bot 创建者且具备编辑权限的账号可发布新版本，当前账号仅可只读查看或复制新建。"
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

      <div class="bot-creator-card">
        <div class="bot-creator-line">
          <span>创建人：<strong data-bot-creator>${esc(creator)}</strong></span>
          <small data-bot-created-at>${esc(createdAtText)}</small>
        </div>
        ${
          snapshots.length > 1
            ? `<label class="bot-ver-picker">版本历史（共 ${snapshots.length} 个版本）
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
              </label>`
            : `<div class="bot-owner-line">当前版本：v${b.version}（最新）</div>`
        }
      </div>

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
                  <div><dt>模型</dt><dd>${esc(b.runtime?.model || b.model || "随任务分配")}</dd></div>
                  <div><dt>思考强度</dt><dd>${esc(b.runtime?.reasoningEffort || b.reasoning_effort || "当前模型未声明思考强度")}</dd></div>
                </dl>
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
      <button type="button" class="primary" data-bot-invite-run="${esc(b.bot_id)}">${icon("users")}邀请加入任务圆桌</button>
    </div>
  </aside>`;
}

function renderAvatarPickerHtml(selectedAvatarId) {
  const avatars = Array.isArray(window.FOW_AVATARS) ? window.FOW_AVATARS : [];
  const normalized =
    typeof window.normalizeBotAvatarId === "function" ? window.normalizeBotAvatarId(selectedAvatarId) : null;
  const selectedLabel = normalized
    ? avatars.find((a) => a.id === normalized)?.label || normalized
    : "自动分配（不指定）";
  return `<div class="bot-avatar-picker" id="bot-avatar-picker">
    <input type="hidden" name="avatar" id="bot-avatar-input" value="${esc(normalized || "")}" />
    <div class="bot-avatar-picker-bar">
      <span>选择 Bot 卡通头像（20 套离线 SVG）</span>
      <span class="meta-chip" id="bot-avatar-selected-label">${esc(selectedLabel)}</span>
    </div>
    <div class="avatar-picker-grid" role="radiogroup" aria-label="选择 Bot 头像">
      <button type="button" class="avatar-tile is-auto ${!normalized ? "is-selected" : ""}" data-avatar-pick="" role="radio" aria-checked="${!normalized}">
        <span>自动分配</span>
        <small>默认</small>
      </button>
      ${avatars
        .map((av) => {
          const isSel = normalized === av.id;
          return `<button type="button" class="avatar-tile ${isSel ? "is-selected" : ""}" data-avatar-pick="${esc(av.id)}" role="radio" aria-checked="${isSel}" title="${esc(av.label)} (${esc(av.id)})">
            ${renderBotAvatar(av.id, 36, "avatar-tile-avatar")}
            <span>${esc(av.label)}</span>
          </button>`;
        })
        .join("")}
    </div>
  </div>`;
}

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

function buildBotFormHtml({ isEdit, initial, existingBots }) {
  const mode = initial.execution_mode === "code_only" ? "code_only" : "agent";
  const domain = initial.domain || "通用";
  const visibility = initial.visibility || "team";
  const gateMode = initial.acceptance_gate?.mode || "none";
  const autoChecks = Array.isArray(initial.acceptance_gate?.auto_checks)
    ? initial.acceptance_gate.auto_checks.join(", ")
    : "";
  const callableSet = new Set(Array.isArray(initial.callable_bots) ? initial.callable_bots : []);
  const refreshTime = initial.memory_refresh_time ?? initial.memoryRefreshTime ?? "";
  const refreshEnabled = Boolean(refreshTime);
  const browserTz = defaultBotTimezone();
  const refreshTz = initial.memory_refresh_timezone ?? initial.memoryRefreshTimezone ?? browserTz;
  const tzOptions = [...new Set([browserTz, refreshTz, ...COMMON_TIMEZONES].filter(Boolean))];
  const skills = Array.isArray(initial.skills) && initial.skills.length ? initial.skills : [];
  const constraintsJson =
    initial.constraints && typeof initial.constraints === "object" && Object.keys(initial.constraints).length
      ? JSON.stringify(initial.constraints, null, 2)
      : "{}";
  const formId = isEdit ? "bot-editor-form" : "create-bot-form";
  const routeKey = isEdit ? "edit-bot-route" : "new-bot-route";
  const selectableBots = (existingBots || []).filter((b) => !isEdit || b.bot_id !== initial.bot_id);

  return `<form id="${formId}" class="bot-create-form" ${isEdit ? `data-edit-bot-id="${esc(initial.bot_id)}" data-base-version="${Number(initial.latest_version ?? initial.version ?? 1)}"` : ""}>
    ${renderAvatarPickerHtml(initial.avatar ?? initial.avatar_id ?? initial.avatarId ?? null)}

    <div class="pair">
      <label>Bot 名称<input name="name" maxlength="80" value="${esc(initial.name || "")}" placeholder="例如：Roofline 瓶颈分析 Bot" required></label>
      <label>业务域<select name="domain">
        ${["PallasKernels", "LLOScope", "开源框架适配", "通用"]
          .map((d) => choiceOption(d, d, domain))
          .join("")}
      </select></label>
    </div>

    <div class="pair">
      ${
        isEdit
          ? `<label>Bot ID（只读 · 基于 v${Number(initial.latest_version ?? initial.version ?? 1)} 发布新版本）<input name="bot_id" value="${esc(initial.bot_id)}" readonly></label>`
          : `<label>Bot ID（可选，自动生成）<input name="bot_id" maxlength="48" value="${esc(initial.bot_id || "")}" placeholder="例如：roofline-analyst"></label>`
      }
      <label>可见性<select name="visibility">
        ${[
          ["team", "团队共享"],
          ["private", "仅自己"],
          ["public", "公开"],
        ]
          .map(([val, lbl]) => choiceOption(val, lbl, visibility))
          .join("")}
      </select></label>
    </div>

    <div class="pair">
      <label>执行模式<select name="execution_mode" id="bot-form-mode">
        <option value="agent" ${mode === "agent" ? "selected" : ""}>Agent 驱动（可配置模型与协作唤起）</option>
        <option value="code_only" ${mode === "code_only" ? "selected" : ""}>强代码约束 · 无 Agent（确定性代码入口）</option>
      </select></label>
      <label>简短描述（可选）<input name="description" maxlength="240" value="${esc(initial.description || "")}" placeholder="一句话说明适用场景"></label>
    </div>

    <label>灵魂与原则（Soul）<textarea name="soul" rows="3" maxlength="2000" placeholder="描述 Bot 的职责定位、工程纪律和禁止越权的边界">${esc(initial.soul || "")}</textarea></label>

    <div class="bot-memory-editor">
      <label>记忆引用（memory_ref，可选）<input name="memory_ref" value="${esc(initial.memory_ref || "")}" placeholder="例如：memory://pallas/roofline"></label>
      <label class="bot-refresh-toggle">
        <input type="checkbox" id="bot-refresh-enabled" name="memory_refresh_enabled" ${refreshEnabled ? "checked" : ""}>
        <span>启用每日记忆刷新计划</span>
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
        <p class="bot-refresh-hint">仅保存每日刷新计划；服务端自动刷新任务未接通前页面会诚实显示「刷新时间已保存，自动刷新未接通」，绝不伪造刷新成功状态。</p>
      </div>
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

    <div id="bot-form-agent-fields" ${mode === "code_only" ? "hidden" : ""}>
      ${routePicker(routeKey, "Agent 运行时配置（可选）")}
      <div class="pair">
        <label>Agent 名称<input name="runtime_agent" value="${esc(initial.runtime?.agent || initial.agent || "codex")}" placeholder="codex"></label>
        <label>自定义模型名（未选本地源时生效）<input name="runtime_model_fallback" value="${esc(initial.runtime?.model || initial.model || "")}" placeholder="例如：gpt-5.4"></label>
      </div>
      <label>受控可唤起 Bot 白名单（callable_bots，按住 Ctrl 多选）
        <select name="callable_bots" multiple size="3">
          ${selectableBots
            .map(
              (b) =>
                `<option value="${esc(b.bot_id)}" ${callableSet.has(b.bot_id) ? "selected" : ""}>${esc(b.name)} (${esc(b.bot_id)})</option>`,
            )
            .join("")}
        </select>
      </label>
    </div>

    <div id="bot-form-code-fields" ${mode === "code_only" ? "" : "hidden"}>
      <div class="code-only-banner" style="margin-bottom:8px">
        ${botModeBadge("code_only")}
        <p>强代码约束模式会自动隐藏模型与思考强度选项，禁止动态委派，确保确定性复现。</p>
      </div>
      <label>代码入口（code_entrypoint，必填）<input name="code_entrypoint" value="${esc(initial.code_entrypoint || "")}" placeholder="例如：fow.packed.metrics:evaluate_roofline"></label>
    </div>

    <div class="pair">
      <label>人工验收门禁<select name="gate_mode">
        ${Object.entries(GATE_MODE_LABELS)
          .map(([k, v]) => choiceOption(k, v, gateMode))
          .join("")}
      </select></label>
      <label>门禁自动检查项（逗号分隔）<input name="auto_checks" value="${esc(autoChecks)}" placeholder="例如：precision, code_constraints"></label>
    </div>

    <label>约束边界（Constraints JSON 对象）<textarea name="constraints_json" rows="3" maxlength="4000">${esc(constraintsJson)}</textarea></label>
  </form>`;
}

function hydrateBotFormModal(form, routeKey, initial) {
  const readyProviders = (ui.providers || []).filter((p) => p.models?.length);
  const routeSel = form.querySelector(`[name="${routeKey}"]`);
  if (routeSel) {
    const initRt = initial?.runtime || null;
    if (initRt?.agentSource) {
      const idx = (ui.providers || []).findIndex((p) => p.id === initRt.agentSource);
      if (idx >= 0) routeSel.value = String(idx);
    }
    routeFields(routeSel, initRt ? { model: initRt.model, effort: initRt.reasoningEffort } : null);
    if (!readyProviders.length && routeSel.options[0]) {
      routeSel.options[0].text = "默认 Agent · 暂未发现本地模型源";
    }
  }
  const modeSel = form.querySelector("#bot-form-mode");
  const syncMode = () => {
    const isCode = modeSel.value === "code_only";
    const agentBox = form.querySelector("#bot-form-agent-fields");
    const codeBox = form.querySelector("#bot-form-code-fields");
    if (agentBox) agentBox.hidden = isCode;
    if (codeBox) codeBox.hidden = !isCode;
  };
  if (modeSel) {
    modeSel.onchange = syncMode;
    syncMode();
  }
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
}

function collectBotFormPayload(form, routeKey, { isEdit }) {
  const f = new FormData(form);
  const name = String(f.get("name") || "").trim();
  if (!name) throw new Error("Bot 名称不能为空。");

  const mode = String(f.get("execution_mode") || "agent");
  const rawAvatar = String(f.get("avatar") || "").trim();
  const avatarId =
    rawAvatar && typeof window.normalizeBotAvatarId === "function"
      ? window.normalizeBotAvatarId(rawAvatar)
      : null;
  if (rawAvatar && !avatarId) {
    throw new Error("头像 ID 无效，请选择 avatar-01 至 avatar-20 或使用默认分配。");
  }

  const refreshEnabled = Boolean(form.querySelector("#bot-refresh-enabled")?.checked);
  let memoryRefreshTime = null;
  let memoryRefreshTimezone = null;
  if (refreshEnabled) {
    const tVal = String(f.get("memory_refresh_time") || "").trim();
    if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(tVal)) {
      throw new Error("每日刷新时间必须为 HH:MM 格式（例如 21:30）。");
    }
    const tzVal = String(f.get("memory_refresh_timezone") || "").trim();
    if (!tzVal) {
      throw new Error("启用每日刷新时必须填写 IANA 时区（例如 Asia/Shanghai）。");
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
    throw new Error("约束边界（Constraints）必须为合法的 JSON 对象。");
  }
  if (!constraints || typeof constraints !== "object" || Array.isArray(constraints)) {
    throw new Error("约束边界（Constraints）必须为 JSON 对象（例如 {}）。");
  }

  const autoChecksRaw = String(f.get("auto_checks") || "").trim();
  const autoChecks = autoChecksRaw
    ? autoChecksRaw
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean)
    : [];

  const payload = {
    name,
    domain: String(f.get("domain") || "通用"),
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

  if (!isEdit) {
    const customId = String(f.get("bot_id") || "").trim();
    if (customId) payload.bot_id = customId;
  }

  if (mode === "code_only") {
    const ep = String(f.get("code_entrypoint") || "").trim();
    if (!ep) throw new Error("强代码约束 Bot 必须填写代码入口（code_entrypoint）。");
    payload.code_entrypoint = ep;
    payload.runtime = null;
    payload.callable_bots = [];
  } else {
    const rt = routeValue(routeKey);
    const agentName = String(f.get("runtime_agent") || "").trim() || "codex";
    const fallbackModel = String(f.get("runtime_model_fallback") || "").trim() || null;
    payload.runtime = {
      agent: agentName,
      agentSource: rt?.id || null,
      model: rt?.model || fallbackModel,
      reasoningEffort: rt?.effort || null,
    };
    payload.code_entrypoint = null;
    const callableSel = form.querySelector('[name="callable_bots"]');
    payload.callable_bots = callableSel
      ? [...callableSel.selectedOptions].map((o) => o.value)
      : [];
  }

  return payload;
}

function openCreateBotModal(cloneFrom = null) {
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
    buildBotFormHtml({ isEdit: false, initial, existingBots }),
    btn("close", "取消") + btn("submit-new-bot", "创建 Bot", "check", "primary"),
  );
  const form = $("#create-bot-form");
  if (form) hydrateBotFormModal(form, "new-bot-route", initial);
}

function openEditBotModal(botId) {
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
    buildBotFormHtml({ isEdit: true, initial: view, existingBots: all }),
    btn("close", "取消") + btn("submit-edit-bot", "发布新版本", "check", "primary"),
  );
  const form = $("#bot-editor-form");
  if (form) hydrateBotFormModal(form, "edit-bot-route", view);
}

async function submitCreateBot() {
  const form = $("#create-bot-form");
  if (!form) return;
  const payload = collectBotFormPayload(form, "new-bot-route", { isEdit: false });
  const res = await api("/bots", payload);
  await loadBotsData();
  const createdBot = res?.bot || res;
  if (createdBot?.bot_id) {
    ui.selectedBotId = createdBot.bot_id;
    ui.selectedBotVersions = ui.selectedBotVersions || {};
    ui.selectedBotVersions[createdBot.bot_id] = Number(createdBot.version || 1);
  }
  dialog.close();
  render();
  $("#notice").textContent = `已创建 Bot：${createdBot?.name || payload.name}`;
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

  const payload = collectBotFormPayload(form, "edit-bot-route", { isEdit: true });
  payload.base_version = baseVersion;

  let res;
  try {
    res = await api(`/bots/${encodeURIComponent(botId)}/versions`, payload);
  } catch (err) {
    if (err.status === 403) {
      throw Object.assign(new Error("无编辑权限：仅该 Bot 创建者可发布新版本。"), { status: 403 });
    }
    if (err.status === 409) {
      throw Object.assign(new Error("版本冲突，请刷新后重试。"), { status: 409 });
    }
    throw err;
  }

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
  $("#notice").textContent = `已发布 ${updatedBot?.name || payload.name} v${updatedBot?.version || baseVersion + 1}`;
}

function openInviteBotToRunModal(botId) {
  const bot = normalizeBotList(ui.bots || []).find((b) => b.bot_id === botId);
  if (!bot) return;
  const candidates = ui.works.filter((w) => !w.teamRecord);
  modal(
    `邀请「${bot.name}」加入任务圆桌`,
    candidates.length
      ? `<p>动态拉群成员将以 <code>source: dynamic</code> 加入目标任务的大圆桌，不会修改冻结模板的固定依赖边。</p>
         <label>目标任务<select id="invite-target-run">${candidates.map((w) => choiceOption(w.work_id, `${w.title} · ${statuses[w.status] || w.status}`)).join("")}</select></label>
         <label>邀请说明（可选）<input id="invite-reason" maxlength="200" placeholder="例如：补充 Roofline 归因分析"></label>`
      : "<p>当前本地工作区暂无可邀请的任务，请先新建任务。</p>",
    candidates.length
      ? btn("close", "取消") +
        `<button class="primary" data-action="confirm-bot-invite" data-bot-id="${esc(bot.bot_id)}">${icon("users")}确认邀请</button>`
      : btn("close", "关闭"),
  );
}

async function triggerBotMemoryRefresh(botId, sourceEl = null) {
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
  if (sourceEl) {
    sourceEl.textContent = "刷新中…";
  }
  try {
    await api(`/bots/${encodeURIComponent(botId)}/memory/refresh`, {});
  } catch (err) {
    if (err.status === 403) {
      throw Object.assign(new Error("无权限触发记忆刷新"), { status: 403 });
    }
    if (err.status === 409) {
      throw Object.assign(new Error("记忆正在刷新中，请稍候"), { status: 409 });
    }
    if (err.status === 501 || err.status === 503) {
      throw Object.assign(new Error("自动刷新服务暂不可用"), { status: err.status });
    }
    throw err;
  }
  // Strictly re-query server-persisted state; never fabricate last_refreshed_at client-side.
  await loadBotsData();
  render();
  $("#notice").textContent = `已同步 ${bot.name || botId} 的最新记忆刷新回执。`;
}
window.triggerBotMemoryRefresh = triggerBotMemoryRefresh;

async function handleBotLibraryAction(el) {
  const d = el.dataset;
  if (d.botRefreshMemory) {
    await triggerBotMemoryRefresh(d.botRefreshMemory, el);
    return true;
  }
  if (d.botEdit) {
    openEditBotModal(d.botEdit);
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
  if (d.action === "submit-edit-bot") {
    await submitEditBot();
    return true;
  }
  if (d.avatarPick !== undefined) {
    const picker = el.closest("#bot-avatar-picker");
    if (picker) {
      const val = d.avatarPick || "";
      const input = picker.querySelector("#bot-avatar-input");
      if (input) input.value = val;
      picker.querySelectorAll(".avatar-tile").forEach((tile) => {
        const active = (tile.dataset.avatarPick || "") === val;
        tile.classList.toggle("is-selected", active);
        tile.setAttribute("aria-checked", String(active));
      });
      const labelEl = picker.querySelector("#bot-avatar-selected-label");
      if (labelEl) {
        const found = (window.FOW_AVATARS || []).find((a) => a.id === val);
        labelEl.textContent = found ? found.label : "自动分配（不指定）";
      }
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
