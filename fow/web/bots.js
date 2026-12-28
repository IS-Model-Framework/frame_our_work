"use strict";
/* Independent Reusable Bot Library (大圆桌目录) & Regia Read-Only Activity Status */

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

function gateModeLabel(mode) {
  return GATE_MODE_LABELS[mode] || "无需人工";
}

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

function filteredBots() {
  const all = ui.bots || [];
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
  const all = ui.bots || [];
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
        <p class="sub">团队可复用 Bot 目录与大圆桌成员池：区分 Agent 驱动与强代码约束，透明展示灵魂、技能、约束与运行状态。</p>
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
      <div class="search-wrap">${icon("search")}<input type="search" id="find-bot" aria-label="搜索 Bot" placeholder="搜索 Bot 名称、ID、标签、灵魂或代码入口" value="${esc(ui.botQuery || "")}"></div>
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
  return `<button type="button" role="listitem" class="bot-card ${isSelected ? "is-selected" : ""}" data-bot-select="${esc(b.bot_id)}" aria-pressed="${isSelected}">
    <div class="bot-card-top">
      <div class="bot-card-title">
        ${icon(b.execution_mode === "code_only" ? "code" : "bot")}
        <strong>${esc(b.name)}</strong>
        <code class="bot-id-tag">${esc(b.bot_id)}</code>
        <span class="ver-pill">v${b.version}</span>
      </div>
      <span class="regia-dot-badge is-${esc(st)}"><i class="regia-dot"></i>${esc(REGIA_STATUS_LABELS[st] || "空闲")}</span>
    </div>
    <p class="bot-card-desc">${esc(b.soul || b.description || "遵循团队工程契约执行。")}</p>
    <div class="bot-card-meta">
      ${botModeBadge(b.execution_mode)}
      <span class="meta-chip">${esc(b.domain || "通用")}</span>
      <span class="meta-chip">${icon("gate")}${esc(gateModeLabel(gateMode))}</span>
      <span class="bot-reuse-count">累计复用 ${countNum} 次</span>
    </div>
  </button>`;
}

function renderBotDrawer(b) {
  const isCode = b.execution_mode === "code_only";
  const gate = b.acceptance_gate || { mode: "none", auto_checks: [] };
  const skills = b.skills || [];
  const callable = b.callable_bots || [];
  const constraints = b.constraints || {};
  const versions = b.versions || [b.version];

  return `<aside class="bot-drawer" aria-label="Bot 详情">
    <div class="stage-inspector-head">
      ${icon(isCode ? "code" : "bot")}
      <h2>${esc(b.name)}</h2>
      <span class="ver-pill">v${b.version}</span>
    </div>
    <div class="stage-inspector-body">
      <div class="stage-meta-row">
        <code>${esc(b.bot_id)}</code>
        <span class="meta-chip">${esc(b.domain || "通用")}</span>
        <span class="meta-chip">可见性：${esc({ team: "团队共享", private: "仅自己", public: "公开" }[b.visibility] || b.visibility || "团队共享")}</span>
      </div>

      <div>${regiaStatusPill(b.runtime_stats, true)}</div>

      ${
        versions.length > 1
          ? `<label>Bot 版本<select id="bot-version-select" data-bot-ver-id="${esc(b.bot_id)}">${versions.map((v) => choiceOption(v, `v${v}`, b.version)).join("")}</select></label>`
          : ""
      }

      <div class="bot-section">
        <h3>灵魂与原则（Soul）</h3>
        <p class="stage-rule">${esc(b.soul || b.description || "未填写定位描述")}</p>
        ${b.memory_ref ? `<div class="bot-kv"><span>记忆引用</span><code>${esc(b.memory_ref)}</code></div>` : ""}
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
                  <div><dt>Agent</dt><dd>${esc(b.runtime?.agent || "codex")}</dd></div>
                  <div><dt>模型</dt><dd>${esc(b.runtime?.model || "随任务分配")}</dd></div>
                  <div><dt>思考强度</dt><dd>${esc(b.runtime?.reasoningEffort || "当前模型未声明思考强度")}</dd></div>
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
        <h3>灵魂、技能与约束</h3>
        ${
          skills.length
            ? skills
                .map(
                  (sk, idx) =>
                    `<details class="skill" ${idx === 0 ? "open" : ""}><summary>${icon("markdown")}<span>${esc(sk.filename || "SKILL.md")}</span><small>v${sk.version || 1}</small></summary><pre>${esc(sk.text || "")}</pre></details>`,
                )
                .join("")
            : '<p class="sub" style="margin:0">暂未挂载 Markdown 技能文件。</p>'
        }
        ${
          Object.keys(constraints).length
            ? `<details class="skill"><summary>${icon("shield")}<span>约束边界（Constraints）</span></summary><pre>${json(constraints)}</pre></details>`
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

function openCreateBotModal() {
  const readyProviders = (ui.providers || []).filter((p) => p.models?.length);
  const existingBots = ui.bots || [];
  modal(
    "新建可复用 Bot",
    `<form id="create-bot-form" class="bot-create-form">
      <div class="pair">
        <label>Bot 名称<input name="name" maxlength="80" placeholder="例如：Roofline 瓶颈分析 Bot" required></label>
        <label>业务域<select name="domain">
          <option value="PallasKernels">PallasKernels</option>
          <option value="LLOScope">LLOScope</option>
          <option value="开源框架适配">开源框架适配</option>
          <option value="通用" selected>通用</option>
        </select></label>
      </div>
      <div class="pair">
        <label>Bot ID（可选，自动生成）<input name="bot_id" maxlength="48" placeholder="例如：roofline-analyst"></label>
        <label>执行模式<select name="execution_mode" id="new-bot-mode">
          <option value="agent">Agent 驱动（可配置模型与协作唤起）</option>
          <option value="code_only">强代码约束 · 无 Agent（确定性代码入口）</option>
        </select></label>
      </div>
      <label>灵魂与原则（Soul）<textarea name="soul" rows="2" maxlength="600" placeholder="描述 Bot 的职责定位、工程纪律和禁止越权的边界"></textarea></label>

      <div id="new-bot-agent-fields">
        ${routePicker("new-bot-route", "Agent 运行时配置（可选）")}
        <label>受控可唤起 Bot 白名单（按住 Ctrl 多选，可选）
          <select name="callable_bots" multiple size="3">
            ${existingBots.map((b) => `<option value="${esc(b.bot_id)}">${esc(b.name)} (${esc(b.bot_id)})</option>`).join("")}
          </select>
        </label>
      </div>

      <div id="new-bot-code-fields" hidden>
        <div class="code-only-banner" style="margin-bottom:8px">
          ${botModeBadge("code_only")}
          <p>强代码约束模式会自动隐藏模型与思考强度选项，禁止动态委派，确保确定性复现。</p>
        </div>
        <label>代码入口（code_entrypoint，必填）<input name="code_entrypoint" placeholder="例如：fow.packed.metrics:evaluate_roofline"></label>
      </div>

      <div class="pair">
        <label>人工验收门禁<select name="gate_mode">
          <option value="none">无需人工</option>
          <option value="before_start">开始前确认</option>
          <option value="after_finish">结束后验收</option>
          <option value="both">起止均验收</option>
        </select></label>
        <label>记忆引用（可选）<input name="memory_ref" placeholder="例如：memory://pallas/roofline"></label>
      </div>
      <label>技能文件正文（SKILL.md，可选）<textarea name="skill_text" rows="3" maxlength="2000" placeholder="粘贴该 Bot 遵循的 Markdown 技能规范"></textarea></label>
    </form>`,
    btn("close", "取消") + btn("submit-new-bot", "创建 Bot", "check", "primary"),
  );

  const routeSel = $('[name="new-bot-route"]');
  if (routeSel) {
    routeFields(routeSel, null);
    if (!readyProviders.length) {
      routeSel.options[0].text = "默认 Agent · 暂未发现本地模型源";
    }
  }
  const modeSel = $("#new-bot-mode");
  const syncModeFields = () => {
    const isCode = modeSel.value === "code_only";
    $("#new-bot-agent-fields").hidden = isCode;
    $("#new-bot-code-fields").hidden = !isCode;
  };
  modeSel.onchange = syncModeFields;
  syncModeFields();
}

async function submitCreateBot() {
  const form = $("#create-bot-form");
  if (!form) return;
  const f = new FormData(form);
  const mode = f.get("execution_mode");
  const payload = {
    name: String(f.get("name") || "").trim(),
    domain: String(f.get("domain") || "通用"),
    execution_mode: mode,
    soul: String(f.get("soul") || "").trim(),
    memory_ref: String(f.get("memory_ref") || "").trim() || null,
    acceptance_gate: { mode: String(f.get("gate_mode") || "none"), auto_checks: [] },
  };
  const customId = String(f.get("bot_id") || "").trim();
  if (customId) payload.bot_id = customId;
  const skillText = String(f.get("skill_text") || "").trim();
  if (skillText) {
    payload.skills = [{ filename: "SKILL.md", version: 1, text: skillText }];
  }
  if (mode === "code_only") {
    const ep = String(f.get("code_entrypoint") || "").trim();
    if (!ep) throw new Error("强代码约束 Bot 必须填写代码入口（code_entrypoint）。");
    payload.code_entrypoint = ep;
  } else {
    const rt = routeValue("new-bot-route");
    payload.runtime = {
      agent: "codex",
      agentSource: rt?.id || null,
      model: rt?.model || null,
      reasoningEffort: rt?.effort || null,
    };
    const callableSel = form.querySelector('[name="callable_bots"]');
    payload.callable_bots = callableSel
      ? [...callableSel.selectedOptions].map((o) => o.value)
      : [];
  }
  const res = await api("/bots", payload);
  await loadBotsData();
  ui.selectedBotId = res.bot.bot_id;
  dialog.close();
  render();
  $("#notice").textContent = `已创建 Bot：${res.bot.name}`;
}

function openInviteBotToRunModal(botId) {
  const bot = (ui.bots || []).find((b) => b.bot_id === botId);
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

async function loadBotsData() {
  const [botsRes, actRes] = await Promise.all([api("/bots"), api("/bots/activity")]);
  ui.bots = botsRes.bots || [];
  ui.botActivity = actRes;
}
