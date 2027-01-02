"use strict";
/* Task Roundtable (大圆桌), Live Event Stream, Human Acceptance Gate,
 * Artifacts Browser, and Dual-Driven Template Studio Builders.
 */

function ensureRunLiveState(workId) {
  ui.runLive ??= {};
  if (!ui.runLive[workId]) {
    ui.runLive[workId] = {
      events: [],
      cursor: 0,
      hasMore: false,
      roundtable: null,
      gates: null,
      artifacts: null,
      selectedArtifactId: null,
      artifactDetail: null,
      loadingEvents: false,
      loadingArtifacts: false,
    };
  }
  return ui.runLive[workId];
}

function teamRunId(work) {
  return work?.teamRecord?.runId || work?.runId || work?.work_id || work;
}

async function fetchArtifactDetail(workId, artifactId) {
  const detail = await api(`/runs/${workId}/artifacts/${encodeURIComponent(artifactId)}`);
  const content = await api(`/runs/${workId}/artifacts/${encodeURIComponent(artifactId)}/content`).catch(() => null);
  if (content?.contentBase64) {
    const bytes = Uint8Array.from(atob(content.contentBase64), (char) => char.charCodeAt(0));
    detail.content = new TextDecoder().decode(bytes);
    detail.contentType = content.contentType || detail.contentType;
  }
  return detail;
}

function defaultGatesForWork(w) {
  return [
    {
      gateId: "contract",
      botName: "合同确认 Bot",
      gateMode: "before_start",
      status: w.contract ? "approved" : "waiting_before",
      attempt: 1,
      downstreamFrozen: false,
      decisions: [],
    },
    {
      gateId: "archive",
      botName: "验收归档 Bot",
      gateMode: "after_finish",
      status: ["archived", "exported"].includes(w.status)
        ? "approved"
        : w.status === "waiting_approval"
          ? "waiting_after"
          : "pending",
      attempt: 1,
      downstreamFrozen: false,
      decisions: [],
    },
  ];
}

function renderHumanGateBar(w) {
  if (!w || w.teamRecord) return "";
  if (["blocked", "cancelled"].includes(w.status)) return "";
  const live = ensureRunLiveState(w.work_id);
  const gates = live.gates || defaultGatesForWork(w);
  const activeGate =
    gates.find((g) => g.status === "rejected") ||
    gates.find((g) => ["waiting_before", "waiting_after", "waiting_approval"].includes(g.status)) ||
    gates.at(-1);
  if (!activeGate) return "";

  const isWaiting = ["waiting_before", "waiting_after", "waiting_approval"].includes(activeGate.status);
  const isDraftContract = Boolean(w.draft && activeGate.gateId === "contract");
  const isRejected = activeGate.status === "rejected";
  const lastDecision = (activeGate.decisions || []).at(-1);

  // Key metrics summary for human signoff
  const summaryBits = [];
  if (isFlex(w)) {
    const pairs = w.trials.map((t) => t.result?.pair).filter(Boolean);
    const best = pairs.at(-1);
    if (best) {
      summaryBits.push(`主核 P50：${ms(best.trial.kernelMs)}`);
      summaryBits.push(`加速：${ratio(best.trial.speedup)}`);
      summaryBits.push(`Roofline：${fmt(best.trial.roofPct, 2)}%`);
    }
  } else if (isLlo(w)) {
    const r = lastCheck(w);
    if (r) summaryBits.push(`通过用例：${r.success}/${r.total}`);
  } else if (w.verification?.receipt?.metrics?.latencyMs != null) {
    summaryBits.push(`复测延迟：${ms(w.verification.receipt.metrics.latencyMs)}`);
  }
  const artifactCount = live.artifacts ? live.artifacts.length : null;
  if (artifactCount != null) summaryBits.push(`产物 ${artifactCount} 份`);

  const barTone = isRejected ? "is-rejected" : isWaiting ? "is-waiting" : "is-ok";
  const statusLabel = isRejected
    ? "已驳回 · 下游已冻结"
    : activeGate.status === "waiting_before"
      ? "待开始前确认"
      : isWaiting
        ? "待人工验收确认"
        : activeGate.status === "approved"
          ? "门禁已通过"
          : "等待上游完成";

  return `<section class="human-gate-bar ${barTone}" id="human-gate-bar" aria-label="人工验收门禁栏">
    <div class="gate-bar-main">
      <span class="gate-bar-icon">${icon(isRejected ? "ban" : "gate")}</span>
      <div class="gate-bar-copy">
        <div class="gate-bar-title">
          <strong>${esc(activeGate.botName)} · 人工验收门禁</strong>
          <span class="meta-chip">${esc(gateModeLabel(activeGate.gateMode))}</span>
          <span class="gate-status-pill ${barTone}">${esc(statusLabel)}</span>
          <small>第 ${activeGate.attempt || 1} 次尝试</small>
        </div>
        ${
          isRejected && lastDecision?.comment
            ? `<p class="gate-reject-note">驳回意见：<b>${esc(lastDecision.comment)}</b> · 下游 Bot 已冻结，修改方案后可显式发起重跑。</p>`
            : `<p class="gate-metrics-line">${summaryBits.length ? esc(summaryBits.join(" · ")) : "核对工作图、执行活动流与关键产物后进行门禁决策。"}</p>`
        }
      </div>
    </div>
    <div class="actions">
      ${
        isDraftContract
          ? `<button type="button" class="primary" data-action="freeze">${icon("check")}确认并冻结合同</button>`
          : isWaiting
          ? `<button type="button" data-gate-reject="${esc(activeGate.gateId)}" data-gate-attempt="${activeGate.attempt || 1}">${icon("ban")}驳回并重跑</button>
             <button type="button" class="primary" data-gate-approve="${esc(activeGate.gateId)}" data-gate-attempt="${activeGate.attempt || 1}">${icon("check")}通过并继续</button>`
          : isRejected
            ? `<button type="button" class="primary" data-gate-approve="${esc(activeGate.gateId)}" data-gate-attempt="${(activeGate.attempt || 1) + 1}">${icon("play")}确认修改并重试第 ${(activeGate.attempt || 1) + 1} 次</button>`
            : `<span class="meta-chip">${icon("shield")}门禁策略：${esc(gateModeLabel(activeGate.gateMode))}</span>`
      }
    </div>
  </section>`;
}

function openGateRejectModal(w, gateId, attempt) {
  modal(
    "驳回验收门禁并冻结下游",
    `<p>驳回 <code>${esc(gateId)}</code>（第 ${attempt} 次尝试）后，下游 Bot 将保持冻结状态，直到你调整参数或配置并显式重试。</p>
     <label>驳回原因（必填）<textarea id="gate-reject-comment" rows="3" maxlength="500" placeholder="说明未达标指标、可疑日志或需要补充的验证项" required></textarea></label>`,
    btn("close", "取消") +
      `<button type="button" class="primary" data-action="confirm-gate-reject" data-gate-id="${esc(gateId)}" data-gate-attempt="${attempt}">${icon("ban")}确认驳回</button>`,
  );
  setTimeout(() => $("#gate-reject-comment")?.focus(), 20);
}

async function submitGateDecision(w, gateId, attempt, actionType, comment = "") {
  const reqId = `req_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const res = await api(`/runs/${w.work_id}/gates/${encodeURIComponent(gateId)}/decision`, {
    attempt: Number(attempt) || 1,
    action: actionType,
    comment,
    requestId: reqId,
  });
  if (actionType === "approve") {
    if (gateId === "contract" && w.draft) {
      await command("contract/freeze", { confirmed: true, digest: w.draft.digest, version: w.version });
    } else if (typeof isLocalRun === "function" && isLocalRun(w) && w.status === "waiting_approval") {
      await command("approve", { confirmed: true, comment });
    } else if (w.status === "waiting_approval" && w.verification && !isFlex(w) && !isLlo(w) && !w.approvals.length) {
      await command("approve", { candidateId: w.verification.candidateId });
    }
  }
  if (dialog.open) dialog.close();
  await fetchRunEvents(w.work_id, true);
  render();
  $("#notice").textContent =
    actionType === "approve"
      ? `门禁 ${gateId} 已通过并继续。`
      : `门禁 ${gateId} 已驳回，下游已冻结，等待显式重试（第 ${res.nextAttempt} 次）。`;
}

function renderRoundtablePanel(w) {
  if (!w || w.teamRecord) return "";
  const live = ensureRunLiveState(w.work_id);
  const g = graphOf(w);
  const fallbackMembers = (g.stages || []).map((s) => ({
    member_id: `tpl:${s.id}`,
    bot_id: s.botId || s.id,
    name: s.name,
    version: s.version || 1,
    execution_mode:
      s.execution_mode || (["initial", "feedback", "diagnose"].includes(s.id) ? "agent" : "code_only"),
    source: "template",
    gateMode: s.gateMode || (s.id === "contract" ? "before_start" : ["verify", "archive"].includes(s.id) ? "after_finish" : "none"),
  }));
  const members = live.roundtable || fallbackMembers;
  const dynamicCount = members.filter((m) => m.source !== "template").length;
  const allEvents = live.events || [];
  const filter = ui.runEventFilter || "all";
  const visibleEvents =
    filter === "all" ? allEvents : allEvents.filter((evItem) => evItem.category === filter);

  const sourceLabels = { template: "模板固定", prompt: "Prompt 引入", dynamic: "动态拉群" };

  return `<section class="roundtable-panel" id="roundtable-panel" aria-label="大圆桌协作与实时执行流">
    <div class="roundtable-header">
      <div>
        <h2>${icon("users")} 任务大圆桌协作 <span class="ver-pill">${members.length} 个 Bot${dynamicCount ? ` · 含 ${dynamicCount} 个动态成员` : ""}</span></h2>
        <small>模板固定拓扑保持不可变；随时从 Bot 库动态邀请专家 Bot 加入本任务圆桌协作。</small>
      </div>
      <div class="actions">
        <button type="button" class="plain" data-action="poll-events">${icon("refresh")}刷新活动流</button>
        <button type="button" data-action="invite-roundtable">${icon("plus")}邀请 Bot 加入圆桌</button>
      </div>
    </div>

    <div class="roundtable-members" role="list">
      ${members
        .map(
          (m) => `<div role="listitem" class="rt-member ${m.source === "dynamic" ? "is-dynamic" : m.source === "prompt" ? "is-prompt" : ""}">
            ${icon(m.execution_mode === "code_only" ? "code" : "bot")}
            <b>${esc(m.name)}</b>
            <small>v${m.version}</small>
            <span class="rt-source-tag is-${esc(m.source)}">${esc(sourceLabels[m.source] || m.source)}</span>
          </div>`,
        )
        .join("")}
    </div>

    <div class="event-stream-box">
      <div class="event-stream-head">
        <h3>${icon("activity")} 实时执行活动流 <small>(${allEvents.length} 条 · 游标 #${live.cursor})</small></h3>
        <div class="pill-group" role="group" aria-label="活动流分类">
          ${[
            ["all", "全部"],
            ["agent", "Agent 进展"],
            ["collaboration", "Bot 协作"],
            ["code", "强代码执行"],
            ["gate", "门禁验收"],
          ]
            .map(
              ([k, labelText]) =>
                `<button type="button" class="filter-pill ${filter === k ? "active" : ""}" data-ev-filter="${k}">${labelText}</button>`,
            )
            .join("")}
        </div>
      </div>
      ${
        visibleEvents.length
          ? `<div class="event-cards">${visibleEvents
              .slice()
              .reverse()
              .map(renderEventCard)
              .join("")}</div>`
          : `<div class="event-empty">${live.loadingEvents ? "正在拉取实时事件流…" : "当前筛选下暂无执行活动。点击上方「刷新活动流」增量拉取最新进展。"}</div>`
      }
    </div>
  </section>`;
}

function renderEventCard(item) {
  const catIcon =
    item.category === "agent"
      ? "sparkles"
      : item.category === "collaboration"
        ? "users"
        : item.category === "gate"
          ? "gate"
          : "code";
  return `<article class="event-card is-${esc(item.status || "ok")}">
    <div class="event-card-top">
      <span class="event-seq">#${item.seq}</span>
      ${icon(catIcon)}
      <strong>${esc(item.title)}</strong>
      <span class="meta-chip">${esc(item.bot_name || item.bot_id || "系统")}</span>
      <span class="mode-mini ${item.execution_mode === "code_only" ? "is-code" : "is-agent"}">${item.execution_mode === "code_only" ? "强代码" : "Agent"}</span>
      <time>${item.timestamp ? date(item.timestamp) : ""}</time>
    </div>
    <p class="event-card-summary">${esc(item.summary || "—")}</p>
    <details class="event-json-toggle">
      <summary>${icon("json")} 查看原始 JSON</summary>
      <pre>${json(item.payload)}</pre>
    </details>
  </article>`;
}

function openInviteRoundtableModal(w) {
  const bots = ui.bots || [];
  modal(
    `邀请 Bot 加入「${w.title}」大圆桌`,
    bots.length
      ? `<p>受邀 Bot 将作为动态成员（<code>source: dynamic</code>）参与本任务讨论与诊断，不修改已冻结的模板依赖拓扑。</p>
         <label>选择可复用 Bot<select id="rt-invite-bot">${bots.map((b) => choiceOption(b.bot_id, `${b.name} (${b.domain} · ${b.execution_mode === "code_only" ? "强代码约束" : "Agent 驱动"} · v${b.version})`)).join("")}</select></label>
         <label>协作原因（可选）<input id="rt-invite-reason" maxlength="200" placeholder="例如：协助核查 XPlane 瓶颈与寄存器溢出"></label>`
      : "<p>正在加载 Bot 库，请稍后重试。</p>",
    bots.length
      ? btn("close", "取消") + btn("confirm-rt-invite", "邀请加入圆桌", "users", "primary")
      : btn("close", "关闭"),
  );
}

function openTaskRoundtable(workId) {
  if (typeof workId !== "string" || !/^work_[0-9a-f]{12}$/.test(workId)) {
    throw new Error("需要权威的本机任务 ID。未找到任务时不会打开圆桌。");
  }
  const work = byId(workId);
  if (!work) throw new Error("任务不在当前工作区，无法打开圆桌。");
  navigate("detail", workId);
  return $("#roundtable-panel");
}

async function submitInviteRoundtable(workId, botId, reason) {
  workId = teamRunId(byId(workId) || workId);
  const requestId = `req_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const receipt = await api(`/runs/${workId}/roundtable/invite`, { botId, reason, requestId });
  if (dialog.open) dialog.close();
  await Promise.all([fetchRunEvents(workId, true), loadBotsData().catch(() => {})]);
  render();
  $("#notice").textContent = receipt?.duplicate ? "Bot 已在任务大圆桌中。" : "已邀请 Bot 加入任务大圆桌。";
  return receipt;
}

function renderArtifactsBrowser(w, compact = false) {
  if (!w || w.teamRecord) return "";
  const live = ensureRunLiveState(w.work_id);
  const items = live.artifacts;
  const activeDetail = live.artifactDetail;
  const selectedId = live.selectedArtifactId || items?.[0]?.artifact_id || null;

  return `<section class="artifacts-browser ${compact ? "is-compact" : ""}" id="artifacts-browser" aria-label="产物 Artifacts 浏览器">
    <div class="spread" style="margin-bottom:10px">
      <div>
        <h2>${icon("artifact")} 产物 Artifacts 浏览器 <span class="ver-pill">${items ? items.length + " 份产物" : "加载中…"}</span></h2>
        <small>安全读取本地运行摘要、日志、YAML 差异与 XPlane Roofline 剖析，支持在线预览与下载。</small>
      </div>
      <button type="button" class="plain" data-action="refresh-artifacts" data-work-id="${esc(w.work_id)}">${icon("refresh")}刷新产物</button>
    </div>
    ${
      !items
        ? `<div class="event-empty">${live.loadingArtifacts ? "正在索引本任务产物…" : "点击「刷新产物」加载本任务产物列表。"}</div>`
        : !items.length
          ? '<div class="event-empty artifact-empty"><strong>尚未生成产物</strong><p>完成基线、候选测量或复测后，产物会自动出现在这里。</p><button type="button" class="plain" data-action="refresh-artifacts" data-work-id="' + esc(w.work_id) + '">' + icon("refresh") + '刷新产物索引</button></div>'
          : `<div class="artifacts-grid">
              <div class="artifacts-list" role="list">
                ${items
                  .map(
                    (a) => `<button type="button" role="listitem" class="artifact-item ${selectedId === a.artifact_id ? "is-selected" : ""}" data-artifact-pick="${esc(a.artifact_id)}" data-work-id="${esc(w.work_id)}" aria-pressed="${selectedId === a.artifact_id}">
                      <div class="artifact-item-top">
                        ${icon(a.type === "diff" ? "diff" : a.type === "json" || a.type === "xplane" ? "json" : "file")}
                        <strong>${esc(a.name)}</strong>
                        <span class="meta-chip">${esc(a.type.toUpperCase())}</span>
                      </div>
                      <small>${esc(a.summary)}</small>
                      <div class="artifact-item-foot">
                        <span>Bot: ${esc(a.bot_id)} v${a.bot_version}</span>
                        <span>${(a.size_bytes / 1024).toFixed(1)} KB</span>
                      </div>
                    </button>`,
                  )
                  .join("")}
              </div>
              <div class="artifact-preview">
                ${
                  activeDetail && activeDetail.artifact?.artifact_id === selectedId
                    ? `<div class="artifact-preview-head">
                        <div>
                          <strong>${icon("eye")} ${esc(activeDetail.artifact.name)}</strong>
                          <small>${esc(activeDetail.artifact.summary)}</small>
                        </div>
                        <button type="button" data-artifact-download="${esc(activeDetail.artifact.artifact_id)}" data-work-id="${esc(w.work_id)}">${icon("download")}下载</button>
                      </div>
                      <pre class="artifact-code">${esc(activeDetail.content || "")}</pre>`
                    : '<div class="event-empty">点击左侧任意产物进行在线预览。</div>'
                }
              </div>
            </div>`
    }
  </section>`;
}

async function fetchRunEvents(workId, reset = false) {
  workId = teamRunId(byId(workId) || workId);
  const live = ensureRunLiveState(workId);
  if (live.loadingEvents) return;
  live.loadingEvents = true;
  try {
    const cursor = reset ? 0 : live.cursor || 0;
    const res = await api(`/runs/${workId}/events?afterSeq=${cursor}&limit=100`);
    if (reset || cursor === 0) {
      live.events = res.events || [];
    } else if (res.events?.length) {
      const seen = new Set(live.events.map((e) => e.seq));
      for (const item of res.events) {
        if (!seen.has(item.seq)) live.events.push(item);
      }
    }
    live.cursor = res.nextCursor ?? live.cursor;
    live.hasMore = !!res.hasMore;
    live.roundtable = res.roundtable || live.roundtable;
    live.gates = res.gates || live.gates;
  } finally {
    live.loadingEvents = false;
  }
}

async function fetchRunArtifacts(workId, autoSelectFirst = true) {
  workId = teamRunId(byId(workId) || workId);
  const live = ensureRunLiveState(workId);
  if (live.loadingArtifacts) return;
  live.loadingArtifacts = true;
  try {
    const res = await api(`/runs/${workId}/artifacts`);
    live.artifacts = res.artifacts || [];
    const targetId = live.selectedArtifactId || (autoSelectFirst ? live.artifacts[0]?.artifact_id : null);
    if (targetId && live.artifacts.some((a) => a.artifact_id === targetId)) {
      live.selectedArtifactId = targetId;
      live.artifactDetail = await fetchArtifactDetail(workId, targetId);
    }
    if (live.artifacts.some((a) => a.artifact_id === "run-log")) {
      if (targetId === "run-log" && live.artifactDetail) {
        live.runLogText = live.artifactDetail.content || "";
      } else {
        const logRes = await fetchArtifactDetail(workId, "run-log").catch(() => null);
        if (logRes) live.runLogText = logRes.content || "";
      }
    }
  } finally {
    live.loadingArtifacts = false;
  }
}

function hydrateRunLivePanels(w) {
  if (!w || w.teamRecord) return;
  const wid = w.work_id;
  Promise.all([fetchRunEvents(wid, false), fetchRunArtifacts(wid, true)])
    .then(() => {
      if (ui.view !== "detail" || ui.id !== wid) return;
      const gateEl = $("#human-gate-bar");
      if (gateEl) gateEl.outerHTML = renderHumanGateBar(w);
      const rtEl = $("#roundtable-panel");
      if (rtEl) rtEl.outerHTML = renderRoundtablePanel(w);
      const logsEl = $("#run-logs-panel");
      if (logsEl && typeof renderRunLogsPanel === "function") logsEl.outerHTML = renderRunLogsPanel(w);
      const artEl = $("#artifacts-browser");
      if (artEl) artEl.outerHTML = renderArtifactsBrowser(w, artEl.classList.contains("is-compact"));
    })
    .catch(() => {});
}

/* ----------------------------------------------------------------------
 * Dual-Driven Template Studio Builders (Prompt-Driven + Structured Builder)
 * ---------------------------------------------------------------------- */

function structuredStateFromEntry(entry) {
  return {
    name: entry.label || "",
    domain: entry.domain || "通用",
    note: entry.note || "",
    bots: (entry.bots || []).map((b) => ({ ...b, dependsOn: [...b.dependsOn] })),
  };
}

function ensureStructuredBuilderState() {
  if (!ui.structuredTpl) {
    const bots = ui.bots || [];
    const seed = bots.slice(0, 3);
    ui.structuredTpl = {
      name: "",
      domain: "PallasKernels",
      note: "",
      bots: seed.map((b, idx) => ({
        id: b.stage_id || `step_${idx + 1}`,
        botId: b.bot_id,
        version: b.version,
        name: b.name,
        execution_mode: b.execution_mode,
        dependsOn: idx ? [seed[idx - 1].stage_id || `step_${idx}`] : [],
        gateMode: b.acceptance_gate?.mode || "none",
      })),
    };
  }
  return ui.structuredTpl;
}

function renderMiniAutoDagPreview(botInstances, title = "实时拓扑预览", editable = false) {
  if (!botInstances?.length) {
    return '<div class="event-empty">请先添加至少一个 Bot 以生成拓扑图。</div>';
  }
  const nodes = botInstances.map((b, idx) => ({
    id: b.id,
    name: b.name || b.botId,
    version: b.version || 1,
    execution_mode: b.execution_mode || "agent",
    gateMode: b.gateMode || "none",
    dependsOn: b.dependsOn || [],
    idx,
  }));
  const idToIdx = new Map(nodes.map((n, i) => [n.id, i]));
  const edges = [];
  for (let i = 0; i < nodes.length; i++) {
    for (const dep of nodes[i].dependsOn) {
      if (idToIdx.has(dep)) edges.push([idToIdx.get(dep), i]);
    }
  }
  const layout = computeTopologicalDagLayout(nodes, edges);
  const edgeSvg = edges
    .map(([i, j]) => {
      const conn = autoDagEdgePath(i, j, layout);
      return `<path d="${conn.d}" data-from="${i}" data-to="${j}" class="blueprint ${conn.cls}" marker-end="url(#arr-mini)"/>`;
    })
    .join("");

  return `<div class="mini-dag-box" ${editable ? "data-structured" : ""}>
    <div class="spread" style="margin-bottom:8px">
      <strong>${icon("fork")} ${esc(title)}</strong>
      <small>${nodes.length} 个 Bot · ${edges.length} 条固定依赖边${layout.hasCycle ? ' · <b class="bad">检测到循环依赖</b>' : ""}</small>
      ${editable ? `<div class="zoom-group">
        <button type="button" data-zoom="-1" aria-label="缩小预览">−</button>
        <button type="button" data-zoom="0">适应</button>
        <button type="button" data-zoom="1" aria-label="放大预览">+</button>
      </div>` : ""}
    </div>
    <div class="viewport mini-dag-viewport">
      <div class="map" style="${editable ? "" : "position:relative;"}width:${layout.width}px;height:${layout.height}px">
        <svg viewBox="0 0 ${layout.width} ${layout.height}" aria-hidden="true">
          <defs><marker id="arr-mini" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><polygon points="0 0,6 3,0 6" fill="var(--border-strong)"/></marker></defs>
          ${edgeSvg}
        </svg>
        ${nodes
          .map((n, i) => {
            const [x, y] = layout.points[i];
            const isCode = n.execution_mode === "code_only";
            const tag = editable ? "button" : "div";
            const action = editable ? `type="button" data-struct-node="${i}" aria-label="编辑 ${esc(n.id)} · ${esc(n.name)}"` : "";
            return `<${tag} ${action} class="stage blueprint mini-stage" style="left:${x}px;top:${y}px">
              <span class="stage-head"><span class="stage-num">${String(i + 1).padStart(2, "0")}</span>${editable && typeof dagBotIcon === "function" ? dagBotIcon(botInstances[i], isCode) : icon(isCode ? "code" : "bot")}<b>${esc(n.name)}</b><em>v${n.version}</em></span>
              <span class="stage-body" title="${esc(n.id)}">${esc(n.id)} · ${isCode ? "强代码约束" : "Agent 驱动"}</span>
              <span class="stage-foot">${icon("gate")}<small>${esc(gateModeLabel(n.gateMode))}</small><i>${n.dependsOn.length ? "依赖 " + n.dependsOn.length : "起点"}</i></span>
            </${tag}>`;
          })
          .join("")}
      </div>
    </div>
  </div>`;
}

function renderPromptTemplateBuilder() {
  const bots = ui.bots || [];
  const state = (ui.promptTpl ??= {
    prompt: "",
    allowedBotIds: [],
    draft: null,
    warnings: [],
  });
  return `<section class="dual-builder-panel" aria-label="Prompt 生成模板">
    <div class="builder-grid">
      <div class="builder-left">
        <h2>${icon("prompt")} Prompt 驱动生成 Bot 拓扑模板</h2>
        <p class="sub">用自然语言描述优化或验收流程，系统将基于团队 Bot 库确定性生成候选 DAG 草稿，支持微调后再保存。</p>
        <label>流程描述 Prompt
          <textarea id="tpl-prompt-input" rows="4" placeholder="例如：优化 Flex Attention Packed16 在 TPU v6e 上的 Roofline，先做静态筛选与基线对照，再迭代调优并独立复测归档">${esc(state.prompt)}</textarea>
        </label>
        <label>限定允许使用的 Bot（可选，留空表示全部可用 Bot）
          <select id="tpl-prompt-allowed" multiple size="5">
            ${bots.map((b) => `<option value="${esc(b.bot_id)}" ${state.allowedBotIds.includes(b.bot_id) ? "selected" : ""}>${esc(b.name)} · ${esc(b.domain)} · ${b.execution_mode === "code_only" ? "强代码" : "Agent"}</option>`).join("")}
          </select>
        </label>
        <div class="actions" style="margin-top:10px">
          <button type="button" class="primary" data-action="generate-tpl-draft">${icon("prompt")}生成模板草稿</button>
          ${state.draft ? `<button type="button" data-action="promote-draft-to-structured">${icon("sliders")}转入结构化微调</button>` : ""}
        </div>
      </div>

      <div class="builder-right">
        ${
          state.draft
            ? `<div class="draft-result-card">
                <div class="spread">
                  <div>
                    <label style="margin:0">模板名称<input id="prompt-draft-name" value="${esc(state.draft.name)}" maxlength="80"></label>
                  </div>
                  <span class="meta-chip">${esc(state.draft.domain)}</span>
                </div>
                ${
                  state.warnings?.length
                    ? `<div class="warning" style="margin:10px 0">${state.warnings.map((wText) => `<div>${icon("warn")} ${esc(wText)}</div>`).join("")}</div>`
                    : ""
                }
                ${renderMiniAutoDagPreview(state.draft.bots, "草稿 Bot 拓扑预览")}
                <div class="actions" style="margin-top:12px;justify-content:flex-end">
                  <button type="button" data-action="promote-draft-to-structured">${icon("edit")}微调 Bot 与依赖</button>
                  <button type="button" class="primary" data-action="save-prompt-draft">${icon("check")}保存为模板</button>
                </div>
              </div>`
            : `<div class="await"><h2>等待生成模板草稿</h2><p>在左侧输入优化或验收目标，点击「生成模板草稿」即可预览自动编排的 Bot DAG。</p></div>`
        }
      </div>
    </div>
  </section>`;
}

function renderStructuredTemplateBuilder() {
  const bots = ui.bots || [];
  const state = ensureStructuredBuilderState();
  return `<section class="dual-builder-panel" aria-label="结构化编排模板">
    <div class="spread" style="margin-bottom:12px;flex-wrap:wrap">
      <div>
        <h2>${icon("sliders")} 结构化编排 Bot 拓扑模板</h2>
        <p class="sub" style="margin:4px 0 0">直接从 Bot 库选取成员、配置 <code>dependsOn</code> 依赖与门禁策略；实时预览自动布局 DAG 并校验无环与强代码约束。</p>
      </div>
      <button type="button" class="primary" data-action="save-structured-tpl">${icon("check")}校验并保存模板</button>
    </div>

    <div class="template-defaults-grid">
      <label>模板名称（必填）<input id="struct-tpl-name" maxlength="80" placeholder="例如：Pallas Roofline 双阶段验收" value="${esc(state.name)}"></label>
      <label>所属业务域<select id="struct-tpl-domain">
        ${["PallasKernels", "LLOScope", "开源框架适配", "通用"].map((d) => choiceOption(d, d, state.domain)).join("")}
      </select></label>
      <label>模板备注<input id="struct-tpl-note" maxlength="300" placeholder="记录拓扑设计说明" value="${esc(state.note)}"></label>
    </div>

    ${renderMiniAutoDagPreview(state.bots, "实时自动布局 DAG 预览", true)}
    <div id="struct-feedback" role="status" aria-live="polite"></div>
    <div id="struct-error" role="alert" tabindex="-1" hidden></div>

    <div class="struct-add-bar">
      <label style="margin:0;flex:1;min-width:220px">从 Bot 库添加成员
        <select id="struct-add-bot">
          ${bots.map((b) => choiceOption(b.bot_id, `${b.name} (${b.bot_id} · ${b.execution_mode === "code_only" ? "强代码约束" : "Agent 驱动"} · v${b.version})`)).join("")}
        </select>
      </label>
      <button type="button" data-action="struct-add-row">${icon("plus")}添加到编排</button>
    </div>

    <div class="table-scroll">
      <table class="measurements struct-table">
        <thead><tr><th>实例 ID</th><th>Bot</th><th>执行模式</th><th>上游依赖（dependsOn）</th><th>人工门禁（gateMode）</th><th>操作</th></tr></thead>
        <tbody>
          ${state.bots
            .map(
              (row, idx) => `<tr data-struct-row="${idx}">
                <td><input class="struct-id-input" aria-label="第 ${idx + 1} 行实例 ID" data-struct-idx="${idx}" data-struct-field="id" value="${esc(row.editId ?? row.id)}"></td>
                <td><b>${esc(row.name)}</b><small>${esc(row.botId)} · v${row.version}</small></td>
                <td>${botModeBadge(row.execution_mode)}</td>
                <td>
                  <div class="dep-checks">
                    ${
                      state.bots
                        .filter((other) => other.id !== row.id)
                        .map(
                          (other) =>
                            `<label class="dep-chip"><input type="checkbox" data-struct-dep="${idx}" value="${esc(other.id)}" ${row.dependsOn.includes(other.id) ? "checked" : ""}>${esc(other.id)}</label>`,
                        )
                        .join("") || '<small class="muted-inline">无其他节点</small>'
                    }
                  </div>
                </td>
                <td>
                  <select aria-label="第 ${idx + 1} 行人工门禁" data-struct-idx="${idx}" data-struct-field="gateMode">
                    ${Object.entries(GATE_MODE_LABELS)
                      .map(([k, v]) => choiceOption(k, v, row.gateMode))
                      .join("")}
                  </select>
                </td>
                <td><button type="button" class="plain" data-struct-remove="${idx}">${icon("close")}移除</button></td>
              </tr>`,
            )
            .join("")}
        </tbody>
      </table>
    </div>
  </section>`;
}
