"use strict";
/* Monitor Center — Regia-style "Bot 监控总览" (Delegation Topology + Live Bot Activity Cards) */

(function () {
  const BM_STATUS_LABELS = {
    busy: "工作中",
    waiting_acceptance: "等待验收",
    idle: "待命",
  };

  const BM_DOMAIN_ORDER = [
    { key: "PallasKernels", label: "PallasKernels" },
    { key: "LLOScope", label: "LLOScope" },
    { key: "开源框架适配", label: "开源框架适配" },
    { key: "通用", label: "通用与自定义" },
  ];

  function bmDomainKey(domain) {
    if (domain === "PallasKernels" || domain === "LLOScope" || domain === "开源框架适配") {
      return domain;
    }
    return "通用";
  }

  function bmFormatSession(bot) {
    const st = bot.status || "idle";
    if (st === "busy") {
      return `运行中 · 活跃 ${bot.active_run_count || 1} 个任务`;
    }
    if (st === "waiting_acceptance") {
      return `等待人工验收 · ${bot.active_run_count || 1} 项待确认`;
    }
    const sec = bot.idle_seconds;
    if (sec == null || !Number.isFinite(sec)) {
      return bot.invocation_count ? "已空闲" : "从未调用 · 待命";
    }
    if (sec < 60) return "空闲，刚刚活跃";
    if (sec < 3600) return `空闲，已 ${Math.floor(sec / 60)} 分钟`;
    if (sec < 86400) return `空闲，已 ${Math.floor(sec / 3600)} 小时`;
    return `空闲，已 ${Math.floor(sec / 86400)} 天`;
  }

  function bmFormatEngine(bot) {
    if (bot.execution_mode === "code_only") {
      return `强代码约束 · ${bot.code_entrypoint || "确定性执行"}`;
    }
    const agent = bot.runtime?.agent || "codex";
    const model = bot.runtime?.model || "随任务分配";
    const effort = bot.runtime?.reasoningEffort ? ` · ${bot.runtime.reasoningEffort}` : "";
    return `${agent} · ${model}${effort}`;
  }

  function bmRefreshInfo(bot) {
    if (typeof window.botMemoryRefreshSummary === "function") {
      return window.botMemoryRefreshSummary(bot);
    }
    if (!bot.memory_refresh_time) {
      return { enabled: false, runtimeEnabled: false, state: "disabled", verified: false, text: "未开启" };
    }
    const tz = bot.memory_refresh_timezone || "Asia/Shanghai";
    return {
      enabled: true,
      runtimeEnabled: false,
      state: "unavailable",
      verified: false,
      text: `每日 ${bot.memory_refresh_time} (${tz}) · 刷新时间已保存，自动刷新未接通`,
    };
  }

  function bmCanRefreshMemory(bot) {
    if (typeof window.botCanTriggerMemoryRefresh === "function") {
      return window.botCanTriggerMemoryRefresh(bot);
    }
    return false;
  }

  function bmCanEdit(bot) {
    return bot.can_edit !== undefined ? Boolean(bot.can_edit) : Boolean(bot.editable);
  }

  function bmFormatCountOrDash(val, suffix = "") {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) {
      return "—";
    }
    return `${Number(val)}${suffix}`;
  }

  function bmFormatOpenItems(openItems) {
    return bmFormatCountOrDash(openItems, " 项");
  }

  function bmCreatorLabel(bot) {
    if (bot.created_by != null && String(bot.created_by).trim() !== "") {
      return String(bot.created_by).trim();
    }
    if (bot.source === "builtin" || bot.source === "asset") return "系统内置";
    return "未知";
  }

  function bmCurrentUserLabel() {
    if (ui.team?.principal?.handle) return `你（${ui.team.principal.handle}）`;
    if (ui.devMode) return "你（开发工作区）";
    return "你（本地开发者）";
  }

  function bmActivityPayload() {
    if (ui.botActivity && Array.isArray(ui.botActivity.bots)) {
      return ui.botActivity;
    }
    const fallbackBots = (ui.bots || []).map((b) => {
      const rs = b.runtime_stats || {};
      return {
        bot_id: b.bot_id,
        version: b.version,
        name: b.name,
        domain: b.domain,
        description: b.description,
        soul: b.soul,
        avatar: b.avatar,
        execution_mode: b.execution_mode,
        runtime: b.runtime,
        code_entrypoint: b.code_entrypoint,
        callable_bots: b.callable_bots || [],
        memory_ref: b.memory_ref,
        memory_refresh_time: b.memory_refresh_time,
        memory_refresh_timezone: b.memory_refresh_timezone,
        memory_refresh_enabled_runtime: b.memory_refresh_enabled_runtime,
        memory_refresh_status: b.memory_refresh_status ?? null,
        last_refreshed_at: b.last_refreshed_at ?? null,
        next_refresh_at: b.next_refresh_at ?? null,
        last_refresh_error: b.last_refresh_error ?? null,
        last_refresh_entry_count: b.last_refresh_entry_count ?? null,
        can_refresh_memory: b.can_refresh_memory,
        created_by: b.created_by,
        created_at: b.created_at,
        can_edit: b.can_edit,
        editable: b.editable,
        source: b.source,
        status: rs.status || "idle",
        active_run_count: rs.active_run_count || 0,
        invocation_count: rs.invocation_count || 0,
        failure_count: rs.failure_count ?? null,
        idle_since: rs.idle_since ?? null,
        idle_seconds: rs.idle_seconds ?? null,
        current_task: rs.current_task ?? null,
        last_request: rs.last_request ?? null,
        open_items: rs.open_items ?? null,
      };
    });
    const busy = fallbackBots.filter((b) => b.status === "busy").length;
    const waiting = fallbackBots.filter((b) => b.status === "waiting_acceptance").length;
    const idle = fallbackBots.length - busy - waiting;
    return {
      summary: {
        total: fallbackBots.length,
        busy,
        waiting_acceptance: waiting,
        idle,
        total_invocations: fallbackBots.reduce((acc, b) => acc + (b.invocation_count || 0), 0),
      },
      bots: fallbackBots,
      delegations: [],
    };
  }

  function buildTopologyHtml(bots, delegations, activeFilter, focusedBotId) {
    const groups = BM_DOMAIN_ORDER.map((meta) => ({
      ...meta,
      bots: bots.filter((b) => bmDomainKey(b.domain) === meta.key),
    })).filter((g) => g.bots.length > 0);

    // Compute deterministic clean geometry for SVG + overlay layout
    const nodeW = 166;
    const nodeH = 56;
    const nodeGapX = 12;
    const nodeGapY = 12;
    const groupPadX = 14;
    const groupPadTop = 34;
    const groupPadBottom = 14;
    const groupGapX = 20;
    const rootW = 216;
    const rootH = 48;
    const rootY = 18;
    const groupTopY = 112;

    let cursorX = 20;
    const groupBoxes = [];
    const nodePos = new Map();
    let maxGroupH = 0;

    for (const grp of groups) {
      const cols = grp.bots.length >= 6 ? 2 : 1;
      const rows = Math.ceil(grp.bots.length / cols);
      const boxW = groupPadX * 2 + cols * nodeW + (cols - 1) * nodeGapX;
      const boxH = groupPadTop + rows * nodeH + Math.max(0, rows - 1) * nodeGapY + groupPadBottom;
      const box = {
        ...grp,
        x: cursorX,
        y: groupTopY,
        w: boxW,
        h: boxH,
        cols,
      };
      grp.bots.forEach((b, idx) => {
        const c = idx % cols;
        const r = Math.floor(idx / cols);
        const nx = box.x + groupPadX + c * (nodeW + nodeGapX);
        const ny = box.y + groupPadTop + r * (nodeH + nodeGapY);
        nodePos.set(b.bot_id, { x: nx, y: ny, w: nodeW, h: nodeH, bot: b });
      });
      groupBoxes.push(box);
      cursorX += boxW + groupGapX;
      if (boxH > maxGroupH) maxGroupH = boxH;
    }

    const totalW = Math.max(760, cursorX - groupGapX + 20);
    const totalH = Math.max(300, groupTopY + maxGroupH + 34);
    const rootX = Math.round((totalW - rootW) / 2);

    // Root -> Group edges
    const rootEdges = groupBoxes
      .map((box) => {
        const sx = rootX + rootW / 2;
        const sy = rootY + rootH;
        const tx = box.x + box.w / 2;
        const ty = box.y;
        const midY = sy + (ty - sy) * 0.55;
        return `<path class="bm-edge-root" d="M${sx} ${sy} C${sx} ${midY} ${tx} ${midY} ${tx} ${ty}" />`;
      })
      .join("");

    // Bot -> Bot delegation edges
    const validDelegations = (delegations || []).filter(
      (d) => nodePos.has(d.fromBotId) && nodePos.has(d.toBotId) && d.fromBotId !== d.toBotId,
    );
    const delEdges = validDelegations
      .map((d) => {
        const a = nodePos.get(d.fromBotId);
        const b = nodePos.get(d.toBotId);
        const ax = a.x + a.w / 2;
        const ay = a.y + a.h;
        const bx = b.x + b.w / 2;
        const by = b.y;
        const sameCol = Math.abs(ax - bx) < 40;
        let pathD;
        if (sameCol && by >= ay - 4) {
          const midY = (ay + by) / 2;
          pathD = `M${ax} ${ay} C${ax} ${midY} ${bx} ${midY} ${bx} ${by}`;
        } else {
          const sx = ax < bx ? a.x + a.w : a.x;
          const sy = a.y + a.h / 2;
          const tx = ax < bx ? b.x : b.x + b.w;
          const ty = b.y + b.h / 2;
          const dx = Math.max(32, Math.abs(tx - sx) * 0.45);
          const c1x = ax < bx ? sx + dx : sx - dx;
          const c2x = ax < bx ? tx - dx : tx + dx;
          pathD = `M${sx} ${sy} C${c1x} ${sy} ${c2x} ${ty} ${tx} ${ty}`;
        }
        const cls = d.active ? "bm-edge-delegate is-active" : "bm-edge-delegate";
        const tip = `${d.fromBotId} → ${d.toBotId}${d.count ? `（${d.count} 次）` : ""}`;
        return `<path class="${cls}" d="${pathD}" marker-end="url(#bm-arrow-${d.active ? "active" : "idle"})"><title>${esc(tip)}</title></path>`;
      })
      .join("");

    const zoom = Number.isFinite(ui.bmZoom) ? ui.bmZoom : 1;

    return `<section class="bm-topo-card" aria-label="Bot 协作关系拓扑图">
      <div class="bm-topo-head">
        <div>
          <h2>${icon("fork")} 谁把工作交给谁</h2>
          <small>按业务域展示 Bot 协作层级与受控唤起路径，点击任意 Bot 节点定位到下方实时卡片（支持 Ctrl + 滚轮缩放）。</small>
        </div>
        <div class="bm-zoom-bar" role="group" aria-label="缩放拓扑图">
          <button type="button" class="plain" data-bm-zoom="-1" title="缩小">−</button>
          <button type="button" class="plain" data-bm-zoom="0" title="恢复默认比例">${Math.round(zoom * 100)}% · 适应</button>
          <button type="button" class="plain" data-bm-zoom="1" title="放大">+</button>
        </div>
      </div>

      <div class="bm-topo-viewport" id="bm-topo-viewport">
        <div class="bm-topo-stage" id="bm-topo-stage" style="width:${totalW}px;height:${totalH}px;transform:scale(${zoom.toFixed(2)})">
          <svg class="bm-topo-svg" viewBox="0 0 ${totalW} ${totalH}" width="${totalW}" height="${totalH}" aria-hidden="true">
            <defs>
              <marker id="bm-arrow-idle" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M1 1.5L7 4L1 6.5" fill="none" stroke="var(--ctp-sapphire)" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/>
              </marker>
              <marker id="bm-arrow-active" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M1 1.5L7 4L1 6.5" fill="none" stroke="var(--ctp-green)" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
              </marker>
            </defs>
            ${rootEdges}
            ${delEdges}
          </svg>

          <div class="bm-root-node" style="left:${rootX}px;top:${rootY}px;width:${rootW}px;height:${rootH}px">
            ${icon("users")}
            <div>
              <strong>${esc(bmCurrentUserLabel())}</strong>
              <small>${bots.length} 个纳管 Bot · ${validDelegations.length} 条唤起路径</small>
            </div>
          </div>

          ${groupBoxes
            .map(
              (box) => `<div class="bm-group-box" style="left:${box.x}px;top:${box.y}px;width:${box.w}px;height:${box.h}px">
                <div class="bm-group-title">
                  <strong>${esc(box.label)}</strong>
                  <span>${box.bots.length} 个 Bot</span>
                </div>
              </div>`,
            )
            .join("")}

          ${bots
            .map((b) => {
              const pos = nodePos.get(b.bot_id);
              if (!pos) return "";
              const st = b.status || "idle";
              const dimmed = activeFilter !== "all" && st !== activeFilter;
              const isFocused = focusedBotId === b.bot_id;
              const avHtml = typeof window.botAvatarHtml === "function" ? window.botAvatarHtml(b, 32, "bm-node-avatar") : "";
              return `<button
                type="button"
                class="bm-topo-node is-${esc(st)} ${dimmed ? "is-dimmed" : ""} ${isFocused ? "is-focused" : ""}"
                style="left:${pos.x}px;top:${pos.y}px;width:${pos.w}px;height:${pos.h}px"
                data-bm-focus="${esc(b.bot_id)}"
                title="${esc(b.name)} · ${esc(BM_STATUS_LABELS[st] || "待命")}"
              >
                ${avHtml}
                <span class="bm-topo-node-text">
                  <strong>${esc(b.name)}</strong>
                  <small><i class="bm-status-dot is-${esc(st)}"></i>${esc(BM_STATUS_LABELS[st] || "待命")}</small>
                </span>
              </button>`;
            })
            .join("")}
        </div>
      </div>

      <div class="bm-topo-legend">
        <span><i class="bm-leg-swatch is-group"></i>团队分组</span>
        <span><i class="bm-leg-swatch is-waiting"></i>等待验收</span>
        <span><i class="bm-leg-swatch is-active"></i>当前活跃</span>
        <span><i class="bm-leg-swatch is-delegate"></i>受控唤起</span>
      </div>
    </section>`;
  }

  function renderBotActivityCard(bot, globalIndex, isFocused) {
    const st = bot.status || "idle";
    const statusText = BM_STATUS_LABELS[st] || "待命";
    const numLabel = `${String(globalIndex).padStart(2, "0")} Bot`;
    const avHtml = typeof window.botAvatarHtml === "function" ? window.botAvatarHtml(bot, 52, "bm-card-avatar") : "";
    const reqContent = bot.current_task
      ? `<span class="bm-req-tag is-current">当前</span>${esc(bot.current_task)}`
      : bot.last_request
        ? `<span class="bm-req-tag is-recent">最近</span>${esc(bot.last_request)}`
        : "—";
    const invCount = Number.isInteger(bot.invocation_count) ? bot.invocation_count : 0;
    const activeCount = Number.isInteger(bot.active_run_count) ? bot.active_run_count : 0;
    const failureText = bmFormatCountOrDash(bot.failure_count, " 次");
    const openText = bmFormatOpenItems(bot.open_items);
    const canEdit = bmCanEdit(bot);
    const refresh = bmRefreshInfo(bot);
    const canRefreshMemory = bmCanRefreshMemory(bot);
    const localBinding =
      typeof window.fowResolveLocalProvider === "function"
        ? window.fowResolveLocalProvider(bot.runtime, bot.execution_mode)
        : null;
    const callableCount = Array.isArray(bot.callable_bots) ? bot.callable_bots.length : 0;
    const permBadge = canEdit
      ? `<span class="bot-perm-chip is-editable">${icon("edit")}可编辑</span>`
      : `<span class="bot-perm-chip is-readonly">只读</span>`;

    return `<article class="bm-bot-card is-${esc(st)} ${isFocused ? "is-focused" : ""}" id="bm-card-${esc(bot.bot_id)}" data-bm-card="${esc(bot.bot_id)}">
      <div class="bm-card-top">
        <div class="bm-card-badges">
          <span class="bm-index-badge">${esc(numLabel)}</span>
          ${permBadge}
          ${callableCount ? `<span class="meta-chip">可唤起 ${callableCount}</span>` : ""}
        </div>
        <span class="bm-status-pill is-${esc(st)}"><i class="bm-status-dot is-${esc(st)}"></i>${esc(statusText)}</span>
      </div>

      <div class="bm-card-header">
        ${avHtml}
        <div class="bm-card-identity">
          <div class="bm-card-name-row">
            <h3>${esc(bot.name)}</h3>
            <span class="ver-pill">v${bot.version || 1}</span>
            <span class="mode-mini ${bot.execution_mode === "code_only" ? "is-code" : "is-agent"}">${bot.execution_mode === "code_only" ? "强代码" : "Agent"}</span>
          </div>
          <p class="bm-card-soul">${esc(bot.soul || bot.description || "遵循团队工程契约执行。")}</p>
        </div>
        <button type="button" class="plain bm-open-btn" data-bm-open-bot="${esc(bot.bot_id)}" title="在 Bot 库打开详情">打开 Bot 详情 ${icon("right")}</button>
      </div>

      <dl class="bm-meta-dl">
        <div><dt>执行引擎</dt><dd><code>${esc(bmFormatEngine(bot))}</code>${localBinding ? `<small style="display:block;margin-top:2px" data-bm-local-provider>${esc(localBinding.source)}${bot.execution_mode !== "code_only" ? " · 按本机 Key 计费" : ""}</small>` : ""}</dd></div>
        <div><dt>会话状态</dt><dd>${esc(bmFormatSession(bot))}</dd></div>
        <div><dt>记忆刷新</dt><dd class="bm-refresh-cell"><span class="bot-refresh-val ${refresh.enabled ? "is-set" : ""} is-${esc(refresh.state)}" data-bm-refresh-status="${esc(bot.bot_id)}" data-refresh-state="${esc(refresh.state)}">${esc(refresh.text)}</span>${canRefreshMemory ? `<button type="button" class="plain bm-refresh-trigger-btn" data-action="refresh-bot-memory-${esc(bot.bot_id)}" data-bot-refresh-memory="${esc(bot.bot_id)}">${icon("refresh")}立即刷新记忆</button>` : ""}</dd></div>
        <div><dt>当前 / 最近请求</dt><dd class="bm-req-cell">${reqContent}</dd></div>
        <div><dt>运行与失败统计</dt><dd>调用 <b>${invCount}</b> 次 · 活跃 <b>${activeCount}</b> · 失败 <b>${esc(failureText)}</b> · 待处理 <b>${esc(openText)}</b></dd></div>
        <div><dt>创建人</dt><dd>${esc(bmCreatorLabel(bot))}</dd></div>
      </dl>
    </article>`;
  }

  function botMonitorPanelView() {
    const act = bmActivityPayload();
    const bots = act.bots || [];
    const summary = act.summary || {
      total: bots.length,
      busy: bots.filter((b) => b.status === "busy").length,
      waiting_acceptance: bots.filter((b) => b.status === "waiting_acceptance").length,
      idle: bots.filter((b) => (b.status || "idle") === "idle").length,
      total_invocations: bots.reduce((a, b) => a + (b.invocation_count || 0), 0),
    };
    const totalInv = Number.isInteger(summary.total_invocations)
      ? summary.total_invocations
      : bots.reduce((a, b) => a + (b.invocation_count || 0), 0);
    const activeFilter = ui.bmStatusFilter || "all";
    const focusedBotId = ui.bmFocusedBotId || null;

    const filtered = activeFilter === "all" ? bots : bots.filter((b) => (b.status || "idle") === activeFilter);
    let runningIndex = 0;
    const groupedSections = BM_DOMAIN_ORDER.map((meta) => {
      const list = filtered.filter((b) => bmDomainKey(b.domain) === meta.key);
      if (!list.length) return "";
      const cardsHtml = list
        .map((bot) => {
          runningIndex += 1;
          return renderBotActivityCard(bot, runningIndex, focusedBotId === bot.bot_id);
        })
        .join("");
      return `<div class="bm-domain-group">
        <div class="bm-domain-head">
          <h3>${icon("layers")} ${esc(meta.label)}</h3>
          <span class="meta-chip">${list.length} 个 Bot</span>
        </div>
        <div class="bm-card-grid">${cardsHtml}</div>
      </div>`;
    }).join("");

    return `<section class="bm-overview" aria-label="Bot 监控总览">
      <div class="bm-status-bar">
        <div class="pill-group" role="group" aria-label="按实时状态筛选 Bot">
          <button type="button" class="bm-filter-pill ${activeFilter === "all" ? "active" : ""}" data-bot-monitor-status="all" aria-pressed="${activeFilter === "all"}">总览 <b>(${summary.total})</b></button>
          <button type="button" class="bm-filter-pill is-busy ${activeFilter === "busy" ? "active" : ""}" data-bot-monitor-status="busy" aria-pressed="${activeFilter === "busy"}"><i class="bm-status-dot is-busy"></i>工作中 <b>(${summary.busy})</b></button>
          <button type="button" class="bm-filter-pill is-waiting ${activeFilter === "waiting_acceptance" ? "active" : ""}" data-bot-monitor-status="waiting_acceptance" aria-pressed="${activeFilter === "waiting_acceptance"}"><i class="bm-status-dot is-waiting_acceptance"></i>等待验收 <b>(${summary.waiting_acceptance})</b></button>
          <button type="button" class="bm-filter-pill is-idle ${activeFilter === "idle" ? "active" : ""}" data-bot-monitor-status="idle" aria-pressed="${activeFilter === "idle"}"><i class="bm-status-dot is-idle"></i>待命 <b>(${summary.idle})</b></button>
          <span class="bm-stat-pill">${icon("activity")}累计调用 <b>${totalInv}</b> 次</span>
        </div>
        <div class="actions">
          <button type="button" class="plain" data-action="refresh-bot-monitor">${icon("refresh")}刷新</button>
        </div>
      </div>

      ${buildTopologyHtml(bots, act.delegations || [], activeFilter, focusedBotId)}

      <section class="bm-cards-section" aria-label="BOT 们在做什么">
        <div class="spread bm-section-head">
          <h2>${icon("bot")} BOT 们在做什么</h2>
          <small>展示 ${filtered.length} / ${bots.length} 个 Bot 的真实运行遥测；无实测数据项显示 —，定时自动刷新未接通时明确提示，绝不伪造执行结果。</small>
        </div>
        ${
          groupedSections ||
          `<div class="await"><h2>当前状态下暂无 Bot</h2><p>切换到「总览」可查看全部 ${bots.length} 个 Bot 的协作拓扑与状态。</p><button type="button" class="plain" data-bot-monitor-status="all">查看全部 Bot</button></div>`
        }
      </section>
    </section>`;
  }

  async function handleBotMonitorAction(el) {
    const d = el.dataset;
    if (d.botMonitorStatus != null) {
      ui.bmStatusFilter = d.botMonitorStatus;
      render();
      return true;
    }
    if (d.action === "refresh-bot-monitor") {
      await loadBotsData();
      render();
      window.fowFeedback?.toast({ variant: "ok", message: "已刷新 Bot 监控状态。" });
      return true;
    }
    if (d.bmZoom != null) {
      const cur = Number.isFinite(ui.bmZoom) ? ui.bmZoom : 1;
      ui.bmZoom = d.bmZoom === "0" ? 1 : Math.max(0.55, Math.min(1.6, Number((cur + 0.15 * Number(d.bmZoom)).toFixed(2))));
      render();
      return true;
    }
    if (d.bmFocus) {
      ui.bmFocusedBotId = d.bmFocus;
      if (ui.bmStatusFilter && ui.bmStatusFilter !== "all") {
        const target = (bmActivityPayload().bots || []).find((b) => b.bot_id === d.bmFocus);
        if (target && (target.status || "idle") !== ui.bmStatusFilter) {
          ui.bmStatusFilter = "all";
        }
      }
      render();
      const card = document.getElementById(`bm-card-${d.bmFocus}`);
      if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
      return true;
    }
    if (d.bmOpenBot) {
      if (!ui.bots?.length) await loadBotsData().catch(() => {});
      ui.selectedBotId = d.bmOpenBot;
      navigate("bots");
      return true;
    }
    return false;
  }

  document.addEventListener(
    "wheel",
    (event) => {
      if (!event.ctrlKey) return;
      const vp = event.target.closest?.("#bm-topo-viewport");
      if (!vp) return;
      event.preventDefault();
      const cur = Number.isFinite(ui.bmZoom) ? ui.bmZoom : 1;
      const delta = event.deltaY < 0 ? 0.1 : -0.1;
      ui.bmZoom = Math.max(0.55, Math.min(1.6, Number((cur + delta).toFixed(2))));
      const stage = $("#bm-topo-stage");
      if (stage) stage.style.transform = `scale(${ui.bmZoom.toFixed(2)})`;
      const fitBtn = document.querySelector('[data-bm-zoom="0"]');
      if (fitBtn) fitBtn.textContent = `${Math.round(ui.bmZoom * 100)}% · 适应`;
    },
    { passive: false },
  );

  window.botMonitorPanelView = botMonitorPanelView;
  window.handleBotMonitorAction = handleBotMonitorAction;
})();
