"use strict";
const ADAPT = "jax-compat-v1";
const LLO = "lloscope-offline-v1";
const specOf = (w) => w.contract || w.draft?.preview;
const isLlo = (w) => [LLO, ADAPT].includes(specOf(w)?.execution_profile_id);
const graphOf = (w) =>
  specOf(w)?.budget?.graph ||
  ui.templates?.graphs?.[specOf(w)?.execution_profile_id || SIM] || {
    version: "?",
    name: "历史任务",
    stages: [],
    nodes: [],
    edges: [],
  };

const graphSummary = (w) => {
  const graph = graphOf(w) || {},
    stages = graph.stages || (graph.nodes || []).map(([id, name, gate]) => ({ id, name, gate })),
    calls = w.calls || [];
  const isStageDone = (stage) => {
    if (isProton(w)) return calls.some((c) => c.instanceId === stage.id && c.status === "succeeded");
    if (stage.id === "contract" && !!w.contract) return true;
    const records = calls.filter((call) => call.stage === stage.id && call.node !== "review@1");
    return records.length > 0 && records.at(-1)?.ok !== false;
  };
  const active = w.draft
    ? { id: "contract" }
    : stages.find((stage) => !isStageDone(stage)) || null;
  return stages.map((stage) => ({
    name: stage.name,
    state: stage.id === active?.id ? "now" : isStageDone(stage) ? "done" : "idle",
  }));
};

const lastCheck = (w) => ev(w, "regression_check").at(-1) || ev(w, "regression").at(-1);
const latestAssets = () =>
  ui.assets.filter((a, i, all) => !a.retired && all.findIndex((b) => b.id === a.id) === i);
const kindNames = { memory: "Memory · 经验", skill: "Skills · 技能", node: "固化技能包 · Bot 绑定" };
const kindIcons = { memory: "memory", skill: "markdown", node: "bot" };
const business = (p) =>
  p === LOCAL_RUN ? "本地仓库运行" : p === PROTON ? PROTON_NAME : p === FLEX
    ? "优化 PallasKernels"
    : p === ADAPT
      ? "开源框架适配"
      : p === LLO
        ? "验收 LLOScope 功能"
        : p === "custom-bot-dag"
          ? "自定义 Bot 编排"
          : "Attention 本地实验";
const mine = (w) => w.created_by === (ui.team?.principal.member || "local-user");
const who = (w) =>
  w.teamRecord?.handle || (mine(w) ? ui.team?.principal.handle || "本机" : w.created_by || "未标注");

function teamDetail(r) {
  return `<section class="page"><p class="sub">${icon("team")} ${esc(r.handle)} · 团队只读摘要</p><h1>${esc(r.title)}</h1><p>${esc(statuses[r.status])} · ${r.used} / ${r.budget} 次尝试 · ${date(r.updated)}</p><h2 class="module">${icon("fork")} Bot 拓扑</h2><p>${r.stages.map(esc).join(" → ") || "尚未配置 Bot"}</p><h2 class="module">${icon("monitor")} 执行环境</h2><p>${esc(r.profile)} · ${esc(r.branch || "无分支")}</p><h2 class="module">${icon("contract")} 合同摘要</h2><code>${esc(r.digest || "尚未冻结")}</code><p class="sub">原始证据和执行操作保留在发起设备。</p></section>`;
}

function teamAssets(kind) {
  const items = (ui.team?.records || []).filter((r) => r.kind === kind && !r.retired);
  if (!items.length) return "";
  return `<h2 class="module">${icon("team")} 团队分享 · ${items.length}</h2>${items
    .map(
      (r) =>
        `<details class="team-entry"><summary>${esc(r.title)} · v${r.version}　${esc(r.handle)}</summary><p>${esc(r.module)} · ${date(r.updated)}</p><pre>${esc(r.text)}</pre></details>`,
    )
    .join("")}`;
}

const isPast = (w) => ["archived", "exported", "cancelled"].includes(w.status);
const groupOf = (w) =>
  w.teamRecord
    ? [FLEX, LLO, ADAPT].includes(w.teamRecord.profile)
      ? w.teamRecord.profile
      : "local"
    : [LOCAL_RUN, FLEX, LLO, ADAPT, PROTON].includes(specOf(w)?.execution_profile_id)
      ? specOf(w).execution_profile_id
      : "local";
const routeOf = (w, k) => specOf(w)?.budget?.models?.[k] || specOf(w)?.budget?.advisors?.[k];
const isCodeOnlyStage = (s) => {
  if (!s) return true;
  if (s.execution_mode) return s.execution_mode === "code_only";
  return !["initial", "feedback", "diagnose", "agent_exec"].includes(s.id);
};

const choiceOption = (value, label, active) =>
  `<option value="${esc(value)}" ${String(active) === String(value) ? "selected" : ""}>${esc(label)}</option>`;
const targetLine = (c) =>
  `${fmt(c.invariants.minSpeedup || 1 / c.target_ratio, 3)}× 基线${c.invariants.minRooflinePct ? " · Roofline ≥ " + c.invariants.minRooflinePct + "%" : ""}`;

const held = (w) => {
  const dispatches = ev(w, "dispatch"),
    latest = dispatches.at(-1),
    unavailable = ev(w, "pool_unavailable").at(-1);
  return (
    latest?.state === "prepared" &&
    unavailable?.name === latest.name &&
    w.evidence.findIndex((e) => e.kind === "pool_unavailable" && e.payload === unavailable) >
      w.evidence.findIndex((e) => e.kind === "dispatch" && e.payload === latest)
  );
};

function taskNext(w) {
  if (held(w)) return "检查 SkyPilot 连接";
  if (ui.running === w.work_id) return "查看运行进度";
  const state = ev(w, "dispatch").at(-1)?.state;
  if (isFlex(w) && ["prepared", "queued", "unknown"].includes(state))
    return {
      prepared: "核对并提交作业",
      queued: "同步作业结果",
      unknown: "按原作业名核对 ID",
    }[state];
  if (w.status === "blocked") return "查看阻塞原因";
  if (w.status === "paused") return "恢复或取消运行";
  if (w.status === "cancelled") return "查看取消记录";
  return (
    {
      draft: "审阅并冻结合同",
      contract_frozen: isLocalRun(w) ? "开始本地运行" : isLlo(w) ? "执行回归" : isFlex(w) ? "准备试验" : "检查基线",
      verifying: isLocalRun(w) ? "核对验收标准" : isLlo(w) ? "独立复跑" : "复测候选",
      waiting_approval: isLocalRun(w)
        ? "确认结果并归档"
        : isFlex(w)
          ? "确认写入实验分支"
          : isLlo(w) || w.approvals.length
            ? "确认归档"
            : "确认结果",
      no_winner: "检查未达标原因",
      exported: "查看实验分支",
      archived: "查看归档证据",
      baseline_ready: isLocalRun(w) ? "执行真实 Agent" : "开始搜索",
      searching: "继续试验",
    }[w.status] || "查看记录"
  );
}

const taskFields = ["任务", "仓库 · 分支", "Bot 模板", "状态", "下一步", "负责人", "更新时间"];

function operationsByWorkId() {
  return new Map((ui.operations || []).map((item) => [item.workId, item]));
}

function taskGroup(p, all) {
  const tasks = all.filter((w) => groupOf(w) === p),
    closed = ui.fold?.[p];
  if (!tasks.length && (p === "local" || ui.query || ui.stateFilter || ui.mine || ui.attentionOnly))
    return "";
  if (p === PROTON && !tasks.length) return "";
  const g = ui.templates.graphs[p];
  const opsMap = operationsByWorkId();
  return `<section class="work-group ${p === ADAPT ? "amber" : p === LLO ? "blue" : p === "local" ? "neutral" : ""}"><div class="group-title"><button data-fold="${p}" aria-expanded="${!closed}">${icon("right")}<i>${profileIcon(p)}</i>${business(p)} <small>${tasks.length}</small></button>${p === PROTON ? `<button data-template="${PROTON}">查看模板</button>` : g ? `<button data-run="${p}">${icon("plus")}新建任务</button>` : "<small>历史任务</small>"}</div>${
    closed
      ? ""
      : !tasks.length
        ? '<p class="group-empty">还没有任务，从模板新建。</p>'
        : `<table class="task-table" aria-label="${business(p)}"><thead><tr>${taskFields.map((t) => `<th scope="col">${t}</th>`).join("")}</tr></thead><tbody>${tasks
            .map((w) => {
              const op = opsMap.get(w.work_id);
              const attnBadge = op
                ? `<span class="attn-badge is-${esc(op.severity)}" title="${esc(op.nextAction)}">${icon(op.severity === "critical" ? "error" : op.severity === "warning" ? "warn" : "activity")}${esc(op.reason)}</span>`
                : "";
              if (w.teamRecord) {
                const r = w.teamRecord;
                const fields = [
                  link(r.id, r.title) + attnBadge,
                  esc(r.branch || "—"),
                  `${r.stages.length} 个 Bot`,
                  label(w),
                  `只读 · ${r.used}/${r.budget} 次`,
                  esc(r.handle),
                  date(r.updated),
                ];
                return `<tr class="run-row ${op ? "has-attention" : ""}">${fields.map((v, i) => `<td data-label="${taskFields[i]}"><div>${v}</div></td>`).join("")}</tr>`;
              }
              const c = specOf(w),
                load = c?.workload || {},
                r = lastCheck(w),
                a = ev(w, "dispatch").at(-1);
              const info = p === LOCAL_RUN
                ? (blockedOf(w)?.reason || load.agent?.label || load.workflow?.name || "本地运行")
                : p === PROTON ? `CPU · ${load.total} 例` : isLlo(w)
                ? r
                  ? `${r.success} / ${r.total} 通过`
                  : `${c?.workload?.tests?.length || 0} 个模块`
                : p === FLEX
                  ? held(w)
                    ? "共享池不可达"
                    : a?.job
                      ? `Job ${a.job}`
                      : a?.request?.heads?.candidate != null
                        ? `候选 ${a.request.heads.candidate} 头`
                        : targetLine(c)
                  : `${w.trials.length} / ${w.max_trials} 次`;
              const repo = p === LOCAL_RUN ? (load.repoName || "本地仓库") : p === PROTON ? "ProtonSamples" : p === FLEX ? "PallasKernels" : isLlo(w) ? "LLOScope" : "本地实验";
              const branch = p === LOCAL_RUN
                ? [load.branch, c?.base_revision?.slice(0, 8)].filter(Boolean).join(" @ ")
                : [
                    load.baseBranch || (p === FLEX ? "perf/flex" : c?.base_revision?.slice(0, 9)),
                    load.branch,
                  ]
                    .filter(Boolean)
                    .join(" → ");
              const summary = graphSummary(w),
                done = summary.filter((stage) => stage.state === "done").length;
              const preview = summary.length
                ? `${done}/${summary.length} Bot · ${summary.find((stage) => stage.state === "now")?.name || "已完成"}`
                : "暂无 Bot";
              const attention =
                !!op ||
                ["waiting_approval", "no_winner"].includes(w.status) ||
                held(w) ||
                ["prepared", "queued", "unknown"].includes(a?.state);
              const fields = [
                `<div class="task-title-cell"><button data-id="${w.work_id}">${esc(w.title)}</button>${attnBadge}</div><div class="task-preview"><span class="sr">${esc(preview)}</span><div aria-hidden="true">${summary
                  .slice(0, 9)
                  .map((stage) => `<i class="${stage.state}" title="${esc(stage.name)}"></i>`)
                  .join("")}</div></div>`,
                `${repo}<small>${esc(branch || "无分支")}</small>`,
                `v${esc(graphOf(w).version)} · ${summary.length} Bot`,
                label(w),
                `${op ? esc(op.nextAction) : taskNext(w)}<small>${esc(info)}</small>`,
                esc(who(w)),
                date(w.updated_at),
              ];
              return `<tr class="run-row ${attention ? "has-attention" : ""}">${fields.map((v, i) => `<td data-label="${taskFields[i]}"><div>${v}</div></td>`).join("")}</tr>`;
            })
            .join("")}</tbody></table>`
  }</section>`;
}

function runList() {
  const opsMap = operationsByWorkId();
  const sevFilter = ui.opsFilter || "all";
  const all = ui.works.filter((w) => {
    const c = specOf(w),
      op = opsMap.get(w.work_id),
      terms = [
        business(groupOf(w)),
        w.title,
        w.objective,
        op?.reason || "",
        w.teamRecord?.branch,
        who(w),
        w.created_by,
        c?.workload.repo,
        c?.workload.branch,
        c?.workload.baseBranch,
        ...(graphOf(w)?.nodes || []).map((n) => n[1]),
        ...(w.calls || []).flatMap((r) => [r.name, r.actor]),
        ...(graphOf(w)?.stages || []).flatMap((s) => (s.children || []).map((n) => n.name)),
      ];
    if (ui.attentionOnly) {
      if (!op) return false;
      if (sevFilter !== "all" && op.severity !== sevFilter) return false;
    }
    return (
      (!ui.mine || mine(w)) &&
      (!ui.stateFilter || w.status === ui.stateFilter) &&
      (ui.archived || ui.attentionOnly || !isPast(w)) &&
      terms
        .join(" ")
        .toLowerCase()
        .includes((ui.query || "").trim().toLowerCase())
    );
  });
  return `${[LOCAL_RUN, FLEX, LLO, ADAPT, PROTON, "local"].map((p) => taskGroup(p, all)).join("") || `<p class="empty">${ui.attentionOnly ? "当前筛选下没有需关注的任务，运行面保持清晰。" : "没有匹配的任务。请调整搜索词或筛选条件。"}</p>`}`;
}

function home() {
  const waitingCount = ui.works.filter((w) =>
    ["draft", "waiting_approval"].includes(w.status),
  ).length;
  const activeCount = ui.works.filter((w) =>
    ["contract_frozen", "baseline_ready", "searching", "verifying"].includes(w.status),
  ).length;
  const archivedCount = ui.works.filter(isPast).length;
  const ops = ui.operations || [];
  const opsCount = ops.length;
  const critCount = ops.filter((o) => o.severity === "critical").length;
  const warnCount = ops.filter((o) => o.severity === "warning").length;
  const sev = ui.opsFilter || "all";
  return `<section class="page hub">
    <div class="heading">
      <div><h1>全部任务 <span class="count">${ui.works.length}</span></h1></div>
      <div class="actions">
        <button type="button" class="attention-pill ${ui.attentionOnly ? "active" : ""} ${critCount ? "has-critical" : opsCount ? "has-warning" : ""}" data-action="toggle-attention" aria-pressed="${!!ui.attentionOnly}">
          ${icon("pulse")}需关注 (${opsCount})
        </button>
        <button class="plain" data-action="fold-all">${ui.fold?.[FLEX] ? "全部展开" : "全部折叠"}</button>
      </div>
    </div>
    ${stats([
      ["待审阅与验收", String(waitingCount), "合同草稿与门禁待确认", "gate"],
      ["执行与复测中", String(activeCount), "运行、搜索与独立复跑", "play"],
      ["已归档与写入", String(archivedCount), "可沉淀技能与经验资产", "archive"],
      ["可用团队 Bot", String((ui.bots || []).length || latestAssets().length), "前往 Bot 库查看大圆桌状态", "bot"],
    ])}
    ${appUpdatePanel({ home: true })}
    ${
      ui.attentionOnly
        ? `<div class="attention-subbar" role="group" aria-label="按告警级别筛选">
            <span>${icon("pulse")} 正在筛选需关注任务（共 ${opsCount} 项）</span>
            <div class="pill-group">
              <button type="button" class="filter-pill ${sev === "all" ? "active" : ""}" data-ops-filter="all">全部 (${opsCount})</button>
              <button type="button" class="filter-pill ${sev === "critical" ? "active" : ""}" data-ops-filter="critical">严重 / 阻断 (${critCount})</button>
              <button type="button" class="filter-pill ${sev === "warning" ? "active" : ""}" data-ops-filter="warning">待确认 / 待同步 (${warnCount})</button>
              <button type="button" class="filter-pill ${sev === "info" ? "active" : ""}" data-ops-filter="info">运行中 (${opsCount - critCount - warnCount})</button>
            </div>
            <button type="button" class="plain" data-action="toggle-attention">显示全部任务</button>
          </div>`
        : ""
    }
    ${ui.team?.error ? `<p class="team-alert" role="status">${icon("warn")} ${esc(ui.team.error)}</p>` : ""}
    ${ui.team && ui.team.principal.role !== "reader" && ui.serverSession.legacyCount && !ui.works.some((w) => !w.teamRecord) ? `<button class="link" data-action="import-work">关联本机旧任务 (${ui.serverSession.legacyCount})</button>` : ""}
    <div class="filterbar">
      <div class="search-wrap">${icon("search")}<input type="search" id="find-run" aria-label="搜索任务" placeholder="搜索任务、仓库、Bot 或负责人" value="${esc(ui.query)}"></div>
      <div class="seg"><button data-owner="all" aria-pressed="${!ui.mine}">全部</button><button data-owner="mine" aria-pressed="${!!ui.mine}">我负责的</button></div>
      <select id="run-state" aria-label="任务状态">${Object.entries({ "": "全部状态", ...statuses })
        .map(([k, v]) => choiceOption(k, v, ui.stateFilter))
        .join("")}</select>
      <label><input id="past" type="checkbox" ${ui.archived ? "checked" : ""}>显示归档 (${archivedCount})</label>
    </div>
    <div id="runs">${runList()}</div>
  </section>`;
}

function pickRoute(el, route) {
  el.value = "";
  if (route) {
    const i = ui.providers.findIndex((p) => p.id === route.id && p.models.includes(route.model));
    if (i >= 0) el.value = String(i);
    else el.add(new Option("来源已失效，请重新选择", "invalid", true, true));
  }
  routeFields(el, route);
}

function contractOrder(c) {
  const { objective, work_id, base_revision, invariants, workload, budget, ...rest } = c;
  const { repo, baseBranch, branch, ...load } = workload;
  return {
    objective,
    work_id,
    base_revision,
    invariants,
    workload: { repo, baseBranch, branch, ...load },
    budget: { maxTrials: budget.maxTrials, models: budget.models, ...budget },
    ...rest,
  };
}

function createForm() {
  const editing = byId(ui.editing),
    preset = ui.nextTemplate,
    d = editing?.draft.spec || (preset ? { ...preset.preset, profile: preset.profile } : null),
    source = byId(ui.parent || d?.parentWorkId),
    defaultProfile = ui.flex?.supported ? FLEX : LOCAL_RUN,
    pick = d?.profile || (source ? CPU : ui.nextProfile || defaultProfile),
    inheritedRoute = d?.models?.defaultRoute || null,
    seed =
      preset?.graph.stages.find((s) => s.attachedNode)?.attachedNode ||
      latestAssets().find((a) => a.id === (ui.nextNode || d?.nodeId));
  ui.nextNode = ui.nextProfile = null;
  content.innerHTML = `<section class="page editor">
    <div class="heading">
      <div><h1>${editing ? "编辑合同" : "新建任务"}</h1><p class="sub">先在合同草稿中冻结本地仓库、分支、真实 Agent、工作流与验收标准，确认后才进入执行。</p></div>
    </div>
    <div class="create-flow" aria-label="新建任务流程"><span class="active">1 填写合同</span><span>2 审阅 Bot 拓扑</span><span>3 冻结后运行</span><small>保存草稿不会开始执行</small></div>
    <div class="form-layout">
      <form id="create">
        ${
          editing || source
            ? `<input type="hidden" name="profile" value="${esc(pick)}"><h2 style="margin-bottom:14px;display:flex;align-items:center;gap:8px">${profileIcon(pick)}${business(pick)}</h2>`
            : `<fieldset><legend>Bot 编排模板</legend><div class="choice templates">${[LOCAL_RUN, FLEX, LLO, ADAPT]
                .map(
                  (p) =>
                    `<label><input type="radio" name="profile" value="${p}" ${p === pick ? "checked" : ""}><b>${profileIcon(p)}${business(p)}</b><small>${p === LOCAL_RUN ? "本地仓库 · 分支 · 真实 Agent" : p === FLEX ? "Packed16 · TPU v6e" : p === ADAPT ? "JAX · 接口兼容验收" : "Git 快照 · 离线断言"}</small></label>`,
                )
                .join("")}</div></fieldset>`
        }
        <label>任务名称<input name="title" maxlength="90" required></label>
        <div id="repo-fields"></div>
        <label>任务目标<textarea name="objective" rows="2" maxlength="1500" required></textarea></label>
        <div id="params"></div>
        <div class="actions"><button type="button" data-action="cancel">取消</button><span class="form-next">保存后进入合同审阅，不会自动运行。</span><button type="submit" disabled class="primary">${editing ? "保存并重新审阅" : "保存合同草稿并审阅"} ${icon("arrow")}</button></div>
      </form>
      <section id="plan">
        <div class="plan-flow-preview">
          <div class="spread"><strong>${icon("fork")} Bot 拓扑预览</strong><small id="plan-stage-count"></small></div>
          <div class="mini-stage-chain" id="plan-stages"></div>
        </div>
        <div class="plan-contract-box">
          <div class="spread"><strong>${icon("json")} 合同预览</strong><small id="preview-state" role="status">等待填写</small><small id="digest"></small></div>
          <pre id="preview" tabindex="0"></pre>
          <small>保存后先审阅合同与 Run 元信息，确认并冻结后才进入执行。</small>
        </div>
      </section>
    </div>
  </section>`;

  const form = $("#create");
  ui.nextTemplate = null;
  if (preset) {
    form.preset = preset;
    for (const radio of form.querySelectorAll("[name=profile]")) radio.disabled = !radio.checked;
    const legend = form.querySelector("legend");
    if (legend)
      legend.textContent = `Bot 编排模板 · v${preset.graph.version}${preset.label ? " · " + preset.label : ""}`;
  }
  form.wid = editing?.work_id || "work_" + crypto.randomUUID().replaceAll("-", "").slice(0, 12);

  function renderPlanStages(p) {
    const g = form.preset?.graph || ui.templates?.graphs?.[p];
    const list = g?.stages || [];
    $("#plan-stage-count").textContent = `${list.length} 个阶段 · v${g?.version || 1}`;
    $("#plan-stages").innerHTML = list
      .map(
        (s, idx) =>
          `<span class="mini-stage-pill">${stageIcon(s.id)}<span>${String(idx + 1).padStart(2, "0")} ${esc(s.name)}</span></span>`,
      )
      .join("");
  }

  function renderLocalBranches(repoInfo, selectedBranch = "") {
    const branchSel = form.elements.branch;
    const statusEl = $("#local-repo-status");
    if (!branchSel) return;
    if (!repoInfo || !repoInfo.valid) {
      branchSel.innerHTML = '<option value="">请先选择有效的本地 Git 仓库</option>';
      branchSel.disabled = true;
      if (statusEl) {
        statusEl.className = "repo-inspect-status is-err";
        statusEl.textContent = repoInfo?.error || "尚未检测到有效的本地 Git 仓库。";
      }
      return;
    }
    const entries = Object.entries(repoInfo.branches || {});
    const chosen = entries.some(([name]) => name === selectedBranch)
      ? selectedBranch
      : entries.some(([name]) => name === repoInfo.currentBranch)
        ? repoInfo.currentBranch
        : entries[0]?.[0] || "";
    branchSel.innerHTML = entries
      .map(([name, sha]) => choiceOption(name, `${name} · ${sha.slice(0, 8)}`, chosen))
      .join("");
    branchSel.disabled = !entries.length;
    if (statusEl) {
      statusEl.className = "repo-inspect-status is-ok";
      statusEl.textContent = `已识别 Git 仓库 ${repoInfo.name} · ${entries.length} 个本地分支${repoInfo.dirty ? ` · 工作区有 ${repoInfo.changedFiles} 项未提交改动` : " · 工作区干净"}`;
    }
  }

  function renderLocalAgentModelFields(selectedAgent = null) {
    const provSel = form.elements.agentProvider;
    const modelSel = form.elements.agentModel;
    const effortSel = form.elements.agentEffort;
    const hintEl = $("#local-agent-hint");
    if (!provSel || !modelSel || !effortSel) return;
    const pid = provSel.value;
    const p = (ui.providers || []).find((item) => item.id === pid) || null;
    const models = p?.models || [];
    if (models.length) {
      const pickedModel = models.includes(selectedAgent?.model) ? selectedAgent.model : models[0];
      modelSel.disabled = false;
      modelSel.innerHTML = models.map((m) => choiceOption(m, m, pickedModel)).join("");
      const syncEffort = () => {
        const efforts = effortValues(p, modelSel.value);
        effortSel.innerHTML = efforts.length
          ? effortOptions(p, modelSel.value)
          : '<option value="">当前模型未声明思考强度</option>';
        effortSel.disabled = !efforts.length;
        if (selectedAgent?.effort && efforts.includes(selectedAgent.effort)) {
          effortSel.value = selectedAgent.effort;
        }
      };
      syncEffort();
      modelSel.onchange = () => {
        syncEffort();
        schedule(false);
      };
      if (hintEl) {
        hintEl.textContent = `已选择本机来源「${p.label}」(${p.wire})。合同仅保存来源引用与模型名，不保存密钥。`;
      }
    } else {
      modelSel.disabled = true;
      modelSel.innerHTML = '<option value="">无可用模型（启动时将报告阻塞原因）</option>';
      effortSel.disabled = true;
      effortSel.innerHTML = '<option value="">当前模型未声明思考强度</option>';
      if (hintEl) {
        hintEl.textContent = p?.reason
          ? `该来源当前不可用：${p.reason}。可先添加自定义来源，或创建后在启动预检查看阻塞原因。`
          : "未检测到已配置模型的真实 Agent。可点击「添加自定义来源」配置，或创建后在启动预检查看具体阻塞原因。";
      }
    }
  }

  async function inspectLocalRepoPath(rawPath, preferredBranch = "") {
    const query = rawPath ? `?path=${encodeURIComponent(rawPath)}` : "";
    const res = await api(`/local/repositories${query}`);
    if (!form.isConnected) return;
    ui.localRepos = {
      ...(ui.localRepos || {}),
      repositories: res.repositories || ui.localRepos?.repositories || [],
      workflows: res.workflows || ui.localRepos?.workflows || [],
    };
    const info = res.inspected || res.repositories?.[0] || { valid: false, error: "未检测到本地仓库" };
    ui.inspectedRepo = info;
    if (info.valid && form.elements.repo) {
      form.elements.repo.value = info.path;
    }
    renderLocalBranches(info, preferredBranch);
    schedule(true);
  }
  form.inspectLocalRepo = () => inspectLocalRepoPath(form.elements.repo?.value?.trim() || "");

  function update() {
    const p = form.elements.profile.value,
      localRun = p === LOCAL_RUN,
      adapt = p === ADAPT,
      llo = p === LLO || adapt,
      flex = p === FLEX,
      desc = llo ? ui.templates.regression : ui.flex;
    renderPlanStages(p);
    const defaults = localRun
      ? [
          "本地仓库参考运行",
          "按合同约束核对目标本地分支，由真实 Agent 输出可执行方案与验收对照清单。",
        ]
      : adapt
        ? ["JAX · 接口兼容验收", "核对 HLO 打印、插件发现与调用关联，逐项比对断言并复跑。"]
        : llo
          ? ["LLOScope · 调用身份与回归判定", "检查真实样例、跨版本证据与 CLI 断言。复跑不得漏项。"]
          : flex
            ? [
                "Flex Attention · Packed16 头分组优化",
                "固定 BF16、512 分块与输入，降低 16 组 TPU 主核 P50 总和，保持 O 与 LSE 精度。",
              ]
            : ["Attention + 输出投影联合优化", "固定上阶段配置，降低输出投影总延迟。"];
    for (const [i, k] of ["title", "objective"].entries()) {
      const el = form.elements[k];
      if (!el.value || el.value === el.dataset.auto) el.value = d?.[k] || defaults[i];
      el.dataset.auto = defaults[i];
    }

    if (localRun) {
      const discovered = ui.localRepos?.repositories || [];
      const initialRepo =
        (d?.repo && discovered.find((r) => r.path === d.repo)) ||
        (ui.inspectedRepo?.valid ? ui.inspectedRepo : null) ||
        discovered[0] ||
        null;
      const repoPathValue = d?.repo || initialRepo?.path || "";
      const workflows = ui.localRepos?.workflows?.length
        ? ui.localRepos.workflows
        : [
            { id: "local-agent-verify", name: "本地仓库执行与验收", stageCount: 5 },
            { id: "local-repo-audit", name: "本地仓库只读诊断", stageCount: 4 },
          ];
      const chosenWorkflow = d?.workflow || workflows[0]?.id || "local-agent-verify";
      const allProviders = ui.providers || [];
      const defaultAgent =
        d?.agent ||
        allProviders.find((item) => item.models?.length) ||
        allProviders[0] ||
        { id: "unconfigured-agent", label: "未配置真实 Agent（启动预检将阻断）", models: [] };
      const providerOptions = allProviders.length
        ? allProviders
            .map((item) =>
              choiceOption(
                item.id,
                `${item.label}${item.models?.length ? ` · ${item.models.length} 个模型` : ` · 未就绪${item.reason ? " (" + item.reason + ")" : ""}`}`,
                defaultAgent.id,
              ),
            )
            .join("")
        : choiceOption("unconfigured-agent", "未检测到已配置的真实 Agent（启动时将报告阻塞原因）", "unconfigured-agent");
      const defaultCriteria =
        d?.acceptanceCriteria ||
        "1. 仓库路径与目标分支提交核对一致；\n2. 真实 Agent 输出结构化分析与执行建议；\n3. 产物含 summary.json、contract.json、run.log 与 agent-output.md，由人工确认验收。";

      $("#repo-fields").innerHTML = `
        ${
          discovered.length
            ? `<label>已发现的本地仓库<select name="repoPick">${discovered
                .map((r) => choiceOption(r.path, `${r.name} (${r.currentBranch}) · ${r.path}`, repoPathValue))
                .join("")}</select></label>`
            : ""
        }
        <label>本地仓库路径
          <div class="repo-inspect-row">
            <input name="repo" value="${esc(repoPathValue)}" placeholder="输入本地 Git 仓库绝对路径" required>
            <button type="button" data-action="inspect-local-repo">${icon("search")}检查仓库</button>
          </div>
          <div id="local-repo-status" class="repo-inspect-status" role="status"></div>
        </label>
        <label>分支<select name="branch" required></select></label>`;

      $("#params").innerHTML = `
        <label>工作流 (Workflow)<select name="workflow">${workflows
          .map((wf) => choiceOption(wf.id, `${wf.name} · ${wf.stageCount} 阶段`, chosenWorkflow))
          .join("")}</select></label>
        <fieldset class="route-picker">
          <legend>真实 Agent</legend>
          <label>Agent / 本机来源<select name="agentProvider">${providerOptions}</select></label>
          <label class="route-model">模型<select name="agentModel"></select></label>
          <label>思考强度<select name="agentEffort"></select></label>
          <div class="spread" style="grid-column:1/-1;margin-top:4px">
            <small id="local-agent-hint" class="hint"></small>
            <button type="button" class="plain" data-action="add-provider">${icon("plus")}添加本机 API 来源</button>
          </div>
        </fieldset>
        <label>验收标准 (Acceptance Criteria)<textarea name="acceptanceCriteria" rows="3" maxlength="2000" required placeholder="写明通过条件、必须检查项和人工确认要求">${esc(defaultCriteria)}</textarea></label>`;

      if (form.elements.repoPick) {
        form.elements.repoPick.onchange = () => {
          form.elements.repo.value = form.elements.repoPick.value;
          inspectLocalRepoPath(form.elements.repo.value);
        };
      }
      if (form.elements.repo) {
        form.elements.repo.onchange = () => {
          inspectLocalRepoPath(form.elements.repo.value.trim());
        };
      }
      form.elements.agentProvider.onchange = () => {
        renderLocalAgentModelFields();
        schedule(true);
      };
      renderLocalBranches(initialRepo, d?.branch || "");
      renderLocalAgentModelFields(d?.agent || null);
      if (repoPathValue && (!initialRepo || initialRepo.path !== repoPathValue)) {
        inspectLocalRepoPath(repoPathValue, d?.branch || "").catch(() => {});
      } else {
        schedule(true);
      }
      return;
    }

    const branches = Object.entries(desc.branches || {}),
      preferredBase =
        d?.baseBranch ||
        (flex
          ? "perf/flex"
          : adapt && !seed
            ? "main"
            : branches.find(
                ([, rev]) =>
                  rev === (seed ? specOf(byId(seed.workId))?.base_revision : desc.revision),
              )?.[0] || "main"),
      base = branches.some(([name]) => name === preferredBase)
        ? preferredBase
        : branches.find(([, rev]) => rev === desc.revision)?.[0] || branches[0]?.[0] || "";
    $("#repo-fields").innerHTML =
      llo || flex
        ? `<div class="pair"><label>本地仓库<select name="repo" title="${esc(desc.repo)}">${choiceOption(desc.repo, flex ? "PallasKernels" : "LLOScope", desc.repo)}</select></label>${adapt ? `<label>基准分支<select name="baseBranch">${branches.map(([b, r]) => choiceOption(b, `${b} · ${r.slice(0, 8)}`, base)).join("")}</select></label>` : ""}</div>${flex || adapt ? `<label>分支<input name="branch" list="local-branches-${form.wid}" value="${esc(d?.branch || "fow/" + form.wid)}" required></label><datalist id="local-branches-${form.wid}">${branches.map(([b]) => `<option value="${esc(b)}"></option>`).join("")}</datalist><small class="repo-note">${adapt ? "首次验收时自动创建工作树。按冻结提交验收，不包含未提交的改动。" : "Packed16 固定使用已验证的 perf/flex 基线；这里只选择实验分支。"}</small>` : '<small class="repo-note">只读验收，仅使用该提交的源码与测试。</small>'}`
        : "";
    $("#params").innerHTML = llo
      ? `<label>验收范围<select name="suite">${Object.entries(desc.suites)
          .filter(([k]) => adapt === (k === "compat"))
          .map(([k, v]) =>
            choiceOption(
              k,
              `${{ compat: "JAX 与后端插件", anchors: "核心样例", extended: "扩展解析", acceptance: "调用身份、门禁与指标" }[k]} · ${v.length} 个模块`,
              d?.suite ||
                (seed
                  ? Object.keys(desc.suites).find(
                      (key) => JSON.stringify(desc.suites[key]) === JSON.stringify(seed.inputs),
                    )
                  : "acceptance"),
            ),
          )
          .reverse()
          .join("")}</select></label>`
      : `<div class="targets"><label>基线提升倍数<input type="number" name="speedup" min="1.000001" step="any" value="${d?.targetRatio ? Number((1 / d.targetRatio).toFixed(4)) : 1.02}" required></label>${flex ? `<label>Roofline 达成率 (%)<input type="number" name="roof" min="0" max="100" step="any" value="${d?.minRooflinePct ?? (d ? 0 : 40)}" required></label>` : ""}<label>尝试预算<input name="budget" type="number" min="1" max="${flex ? 7 : 64}" value="${d?.maxTrials || 3}" required></label></div>${routePicker("defaultRoute", "默认模型")}`;
    if (!llo) pickRoute(form.elements.defaultRoute, inheritedRoute);
    schedule(true);
  }

  let timeout,
    seq = 0;
  function schedule(immediate = false) {
    if (!form.isConnected) return;
    const id = ++seq;
    clearTimeout(timeout);
    form.previewDigest = null;
    const submitBtn = form.querySelector("[type=submit]");
    if (submitBtn) submitBtn.disabled = true;
    const previewStateEl = $("#preview-state");
    const digestEl = $("#digest");
    const previewEl = $("#preview");
    if (previewStateEl) previewStateEl.textContent = "正在生成合同预览…";
    if (digestEl) digestEl.textContent = "校验中…";
    if (previewEl) previewEl.textContent = "";
    const run = async () => {
      try {
        if (!form.isConnected) return;
        const spec = formSpec(form, editing);
        if (editing) spec.editId = editing.work_id;
        const result = await api("/preview", spec);
        if (id !== seq || !form.isConnected) return;
        if (result.preview?.budget?.graph?.stages) {
          const stagesList = result.preview.budget.graph.stages;
          $("#plan-stage-count").textContent = `${stagesList.length} 个阶段 · v${result.preview.budget.graph.version || 1}`;
          $("#plan-stages").innerHTML = stagesList
            .map(
              (s, idx) =>
                `<span class="mini-stage-pill">${stageIcon(s.id)}<span>${String(idx + 1).padStart(2, "0")} ${esc(s.name)}</span></span>`,
            )
            .join("");
        }
        $("#preview").textContent = JSON.stringify(contractOrder(result.preview), null, 2);
        $("#preview-state").textContent = "合同已生成，可保存并审阅。";
        $("#digest").textContent = `摘要 ${result.digest.slice(0, 12)}`;
        form.previewDigest = result.digest;
        form.querySelector("[type=submit]").disabled = false;
      } catch (e) {
        if (id === seq && form.isConnected) {
          $("#preview-state").textContent = `无法生成合同预览：${e.message}`;
          $("#digest").textContent = "未通过";
          $("#preview").textContent = e.message;
        }
      }
    };
    if (immediate) run();
    else timeout = setTimeout(run, 180);
  }
  form.oninput = (e) => (e.target.name === "profile" ? update() : schedule(false));
  update();
  form.elements.title.focus();
}

function formSpec(form, editing) {
  const f = new FormData(form),
    p = f.get("profile"),
    old = editing?.draft.spec;
  const data = {
    title: f.get("title"),
    objective: f.get("objective"),
    maxTrials: [LOCAL_RUN, LLO, ADAPT].includes(p) ? 1 : Number(f.get("budget")),
  };
  if (p === LOCAL_RUN) {
    const providerId = String(f.get("agentProvider") || "").trim();
    const provider = (ui.providers || []).find((item) => item.id === providerId) || null;
    const model = String(f.get("agentModel") || "").trim();
    const effort = String(f.get("agentEffort") || "").trim();
    data.repo = String(f.get("repo") || "").trim();
    data.branch = String(f.get("branch") || "").trim();
    data.workflow = String(f.get("workflow") || "local-agent-verify").trim();
    data.acceptanceCriteria = String(f.get("acceptanceCriteria") || "").trim();
    data.agent = {
      id: providerId || "unconfigured-agent",
      label: provider?.label || "未配置真实 Agent",
      ...(model ? { model } : {}),
      ...(effort ? { effort } : {}),
    };
  } else {
    if ([LLO, FLEX, ADAPT].includes(p)) Object.assign(data, { repo: f.get("repo") });
    if (p === ADAPT) data.baseBranch = f.get("baseBranch");
    if ([LLO, ADAPT].includes(p)) {
      data.suite = f.get("suite");
      if (p === ADAPT) data.branch = f.get("branch");
    } else {
      data.targetRatio = 1 / Number(f.get("speedup"));
      if (p === FLEX)
        Object.assign(data, { branch: f.get("branch"), minRooflinePct: Number(f.get("roof")) });
      if (f.get("defaultRoute") === "invalid") throw Error("请重新选择模型。");
      data.models = { ...old?.models, defaultRoute: routeValue("defaultRoute") };
    }
  }
  if (form.preset) {
    const preset = form.preset.preset;
    Object.assign(data, {
      templateVersion: form.preset.graph.version,
      ...(preset.stageVersions ? { stageVersions: preset.stageVersions } : {}),
      ...(preset.choices ? { choices: preset.choices } : {}),
      ...(preset.nodeId ? { nodeId: preset.nodeId } : {}),
      ...(preset.nodeStage ? { nodeStage: preset.nodeStage } : {}),
    });
  }
  if (editing) Object.assign(data, { version: editing.version, digest: editing.draft.digest });
  else {
    data.profile = p;
    data.workId = form.wid;
    if (ui.parent) data.parentWorkId = ui.parent;
  }
  return data;
}

async function saveForm(form) {
  if (!form.previewDigest) return;
  const editing = byId(ui.editing),
    data = { ...formSpec(form, editing), previewDigest: form.previewDigest };
  const w = await api(editing ? `/works/${editing.work_id}/contract/edit` : "/works", data);
  ui.works = [w, ...ui.works.filter((a) => a.work_id !== w.work_id)];
  navigate("detail", w.work_id);
}

function draftView(w) {
  const c = specOf(w);
  const needsUpdate = graphOf(w).version === 1 && [FLEX, LLO].includes(c.execution_profile_id);
  return `<section class="page">
    <div class="heading">
      <div>
        <div class="title"><h1>${esc(w.title)}</h1>${label(w)}</div>
        <p class="objective">${esc(w.objective)}</p>
      </div>
      <div class="actions">
        ${btn("cancel-run", "取消运行", "ban")}
        ${btn("edit-draft", needsUpdate ? "更新旧版草稿" : "编辑合同", "edit")}
        ${needsUpdate ? "<small>请先核对新版验收门槛，门禁条提供冻结合同操作</small>" : btn("freeze", "确认并冻结合同", "check", "primary")}
      </div>
    </div>
    ${runMetaStrip(w)}
    ${renderCancelConfirm(w)}
    ${renderHumanGateBar(w)}
    ${renderRunContext(w)}
    <div class="draft-strip">
      ${icon("git")}<code>${esc(c.workload.baseBranch || c.execution_profile_id)} @ ${esc(c.base_revision.slice(0, 8))}</code>
      <span>${isLocalRun(w) ? esc(c.workload.workflow?.name || "本地工作流") + " · " + esc(c.workload.agent?.label || "未配置 Agent") : isLlo(w) ? c.workload.tests.length + " 个模块 · 两次清单一致" : targetLine(c) + " · " + w.max_trials + " 次"}</span>
      ${btn("json-contract", "合同预览", "json", "plain")}
      ${![LOCAL_RUN, "local"].includes(groupOf(w)) && !needsUpdate ? btn("insert-node", "绑定经验技能包", "plus") + btn("save-template", "另存为模板版本", "fork") : ""}
    </div>
    ${graph(w)}
    ${renderRoundtablePanel(w)}
  </section>`;
}

function stagesFor(g) {
  const stages = g.stages || (g.nodes || []).map(([id, name, gate]) => ({
      id,
      name,
      gate,
      version: g.version,
      requires: [],
      children: [],
    }));
  const byIdMap = new Map(stages.map((stage) => [stage.id, stage]));
  return stages.map((stage) => ({
    ...stage,
    requires: stage.requires || [],
    children: stage.children || [],
    attachedNode: stage.attachedNode,
    parents: (stage.requires || []).map((id) => byIdMap.get(id)).filter(Boolean),
  }));
}

function svgEdgeLabel(x, y, text) {
  const w = Math.max(46, text.length * 13 + 14);
  return `<g class="edge-label"><rect x="${x - w / 2}" y="${y - 10}" width="${w}" height="18" rx="4"/><text x="${x}" y="${y + 3}" text-anchor="middle">${text}</text></g>`;
}

/* General Topological Auto-Layout DAG Engine (handles arbitrary Bot counts & parallel branches) */
const DAG_CARD_W = 176;
const DAG_CARD_H = 114;
const DAG_COL_GAP = 54;
const DAG_ROW_GAP = 24;
const DAG_PAD_X = 20;
const DAG_PAD_Y = 22;

function computeTopologicalDagLayout(nodes, edges) {
  const n = nodes.length;
  if (!n) return { width: 400, height: 160, points: [], cols: [], hasCycle: false, cardW: DAG_CARD_W, cardH: DAG_CARD_H };

  // Separate forward DAG edges from back-edges using DFS colors
  const adj = Array.from({ length: n }, () => []);
  for (const [u, v] of edges) {
    if (u >= 0 && u < n && v >= 0 && v < n && u !== v) adj[u].push(v);
  }
  const color = new Array(n).fill(0); // 0=unvisited, 1=visiting, 2=done
  const backSet = new Set();
  let hasCycle = false;

  function dfs(u) {
    color[u] = 1;
    for (const v of adj[u]) {
      if (color[v] === 1) {
        backSet.add(`${u}->${v}`);
        hasCycle = true;
      } else if (color[v] === 0) {
        dfs(v);
      }
    }
    color[u] = 2;
  }
  for (let i = 0; i < n; i++) {
    if (color[i] === 0) dfs(i);
  }

  // Compute longest-path topological column on forward edges
  const inDeg = new Array(n).fill(0);
  const fwd = Array.from({ length: n }, () => []);
  for (const [u, v] of edges) {
    if (u >= 0 && u < n && v >= 0 && v < n && u !== v && !backSet.has(`${u}->${v}`)) {
      fwd[u].push(v);
      inDeg[v]++;
    }
  }
  const col = new Array(n).fill(0);
  const queue = [];
  for (let i = 0; i < n; i++) {
    if (inDeg[i] === 0) queue.push(i);
  }
  const order = [];
  while (queue.length) {
    const u = queue.shift();
    order.push(u);
    for (const v of fwd[u]) {
      col[v] = Math.max(col[v], col[u] + 1);
      inDeg[v]--;
      if (inDeg[v] === 0) queue.push(v);
    }
  }
  // Fallback for any disconnected/cyclic nodes
  for (let i = 0; i < n; i++) {
    if (!order.includes(i)) col[i] = i;
  }

  const maxCol = Math.max(0, ...col);
  const columns = Array.from({ length: maxCol + 1 }, () => []);
  for (let i = 0; i < n; i++) columns[col[i]].push(i);

  const maxRows = Math.max(1, ...columns.map((c) => c.length));
  const contentH = maxRows * DAG_CARD_H + (maxRows - 1) * DAG_ROW_GAP;
  const extraBottom = backSet.size ? 44 : 0;
  const width = DAG_PAD_X * 2 + (maxCol + 1) * DAG_CARD_W + maxCol * DAG_COL_GAP;
  const height = DAG_PAD_Y * 2 + contentH + extraBottom;

  const points = new Array(n);
  for (let c = 0; c <= maxCol; c++) {
    const colNodes = columns[c];
    const colH = colNodes.length * DAG_CARD_H + (colNodes.length - 1) * DAG_ROW_GAP;
    const startY = DAG_PAD_Y + Math.round((contentH - colH) / 2);
    const x = DAG_PAD_X + c * (DAG_CARD_W + DAG_COL_GAP);
    colNodes.forEach((nodeIdx, rowIdx) => {
      points[nodeIdx] = [x, startY + rowIdx * (DAG_CARD_H + DAG_ROW_GAP)];
    });
  }

  return { width, height, points, cols: col, backSet, hasCycle, cardW: DAG_CARD_W, cardH: DAG_CARD_H };
}

function autoDagEdgePath(i, j, layout, isDelegate = false) {
  const [x1, y1] = layout.points[i];
  const [x2, y2] = layout.points[j];
  const W = layout.cardW || DAG_CARD_W;
  const H = layout.cardH || DAG_CARD_H;
  const isBack = layout.backSet?.has(`${i}->${j}`) || x2 <= x1;

  if (isDelegate) {
    const sx = x1 + W / 2;
    const sy = y1;
    const tx = x2 + W / 2;
    const ty = y2;
    const lift = Math.max(12, Math.min(sy, ty) - 24);
    return {
      d: `M${sx} ${sy} C${sx} ${lift} ${tx} ${lift} ${tx} ${ty - 4}`,
      cls: "delegate",
      mid: [(sx + tx) / 2, lift + 4],
    };
  }

  if (isBack) {
    const sx = x1 + W / 2;
    const sy = y1 + H;
    const tx = x2 + W / 2;
    const ty = y2 + H;
    const busY = layout.height - 16;
    return {
      d: `M${sx} ${sy} C${sx} ${busY} ${tx} ${busY} ${tx} ${ty + 5}`,
      cls: "loop",
      mid: [(sx + tx) / 2, busY - 6],
    };
  }

  const sx = x1 + W;
  const sy = y1 + H / 2;
  const tx = x2 - 5;
  const ty = y2 + H / 2;
  const span = Math.max(24, (tx - sx) * 0.48);
  return {
    d: `M${sx} ${sy} C${sx + span} ${sy} ${tx - span} ${ty} ${tx} ${ty}`,
    cls: "",
    mid: [(sx + tx) / 2, (sy + ty) / 2],
  };
}

function renderStageInspectorPanel(w, key) {
  const c = specOf(w),
    g = graphOf(w),
    s = stagesFor(g).find((t) => t.id === key);
  if (!s) return "";
  const calls = (w.calls || []).filter((a) => a.stage === key),
    route = routeOf(w, key),
    edit = !!w.draft && !(g.version === 1 && [FLEX, LLO].includes(c.execution_profile_id)),
    codeOnly = isCodeOnlyStage(s),
    automatic = ["initial", "feedback", "diagnose"].includes(key);
  const items = nodeList(s, calls, "run");
  const gateMode =
    s.gateMode ||
    (s.id === "contract" ? "before_start" : ["verify", "archive"].includes(s.id) ? "after_finish" : "none");
  const botMeta = (ui.bots || []).find((b) => b.stage_id === s.id && (!b.profile || b.profile === c.execution_profile_id)) ||
    (ui.bots || []).find((b) => b.bot_id === s.botId);

  const editor = codeOnly
    ? `<div class="code-only-banner">
        ${botModeBadge("code_only")}
        <p>该 Bot 由确定性代码驱动，已隐藏模型与思考强度配置，确保验收与测量可复现。</p>
        <div class="bot-kv"><span>代码入口</span><code>${esc(s.code_entrypoint || botMeta?.code_entrypoint || s.children?.[0]?.source || `fow.workflow:${s.id}`)}</code></div>
      </div>`
    : edit
      ? routePicker("stage-route", "Agent 运行配置").replace(
          "内置策略 · 不调用模型",
          key === "diagnose" ? "不调用模型" : "内置策略",
        ) +
        (key in stages
          ? '<label class="inherit"><input id="inherit" type="checkbox"> 跟随任务默认模型</label>'
          : "") +
        (s.selected
          ? `<label>策略技能版本<select id="skill-ref">${s.children.map((n) => choiceOption(n.ref, n.name + " · v" + n.version, s.selected)).join("")}</select></label>`
          : "")
      : route
        ? `<div class="agent-runtime-card">
            ${botModeBadge("agent")}
            <dl class="bot-kv-grid">
              <div><dt>来源</dt><dd>${esc(route.label)}</dd></div>
              <div><dt>模型</dt><dd>${esc(route.model)}</dd></div>
              <div><dt>思考强度</dt><dd>${esc(route.effort || "当前模型未声明思考强度")}</dd></div>
            </dl>
            <div style="margin-top:8px">${btn("handoff", "查看 Bot 交接包", "file")}</div>
          </div>`
        : `<div class="agent-runtime-card">${botModeBadge("agent")}<p class="sub" style="margin:6px 0 0">当前使用内置策略，未绑定外部大模型。</p></div>`;

  const titleId = dialog.open ? "" : 'id="dialog-title"';
  return `<aside class="stage-inspector" aria-label="Bot 详情与配置">
    <div class="stage-inspector-head">
      ${stageIcon(s.id)}
      <h2 ${titleId}>${esc(s.name)} Bot · v${s.version}</h2>
      <button type="button" data-action="close-inspector" class="icon-button" aria-label="关闭" title="关闭">${icon("close")}</button>
    </div>
    <div class="stage-inspector-body">
      <div class="stage-meta-row">
        ${botModeBadge(codeOnly ? "code_only" : "agent")}
        <span class="meta-chip">${icon("gate")}${esc(gateModeLabel(gateMode))}</span>
        <span class="meta-chip">${icon("clock")}本次 ${calls.length} 次</span>
      </div>
      <div class="stage-meta-row">
        <span class="meta-chip">${icon("fork")}上游依赖：${s.parents.map((t) => esc(t.name)).join("、") || "无（起点）"}</span>
      </div>
      ${edit && s.instructions ? `<label>Bot 版本<select id="stage-version">${s.versions.map((v) => choiceOption(v, `v${v}`, s.version)).join("")}</select></label>` : ""}
      <p class="stage-rule" id="stage-rule">${esc(s.gate)}</p>
      ${editor}
      ${
        !codeOnly && botMeta?.callable_bots?.length
          ? `<div class="bot-callable-box"><small>受控可唤起 Bot 白名单</small><div class="chip-row">${botMeta.callable_bots.map((cid) => `<span class="meta-chip is-delegate">${icon("send")}${esc(cid)}</span>`).join("")}</div></div>`
          : ""
      }
      <h3>灵魂、技能与约束</h3>
      <div id="node-list">${items}</div>
      ${attachedPreview(s.attachedNode)}
      ${
        calls.length
          ? `<h3>本次调用记录 · ${calls.length} 次</h3>${calls
              .map(
                (x) =>
                  `<details class="receipt"><summary>${icon(x.ok ? "check" : "error")}<span>${esc(x.name)} · ${esc(x.actor)}</span><small class="${x.ok ? "good" : "bad"}">${x.ok ? "完成" : "失败"}</small></summary><small>${esc(x.node)} · ${esc(x.proof)}</small><pre>${json(x.info)}</pre></details>`,
              )
              .join("")}`
          : ""
      }
    </div>
    <div class="stage-inspector-foot">
      ${key === "contract" ? btn("json-contract", "合同预览", "json") : ""}
      ${
        edit && !codeOnly
          ? btn("apply-stage", "保存 Bot 配置", "check", "primary")
          : edit && s.instructions
            ? btn("apply-stage", "保存 Bot 版本", "check", "primary")
            : !edit && !automatic && !codeOnly && route
              ? btn("stage-review", "请求 Bot 建议", "bolt", "primary")
              : ""
      }
    </div>
  </aside>`;
}

function hydrateStageInspector() {
  const w = current();
  if (!w || ui.view !== "detail" || !ui.node) return;
  const key = ui.node,
    g = graphOf(w),
    s = stagesFor(g).find((t) => t.id === key);
  if (!s) return;
  const calls = (w.calls || []).filter((a) => a.stage === key);
  const field = $("[name=stage-route]");
  if (field) {
    pickRoute(field, routeOf(w, key));
    const inherit = $("#inherit");
    if (inherit) {
      inherit.checked = !Object.hasOwn(w.draft.spec.models || {}, key);
      const follow = () => {
        if (inherit.checked) pickRoute(field, w.draft.spec.models?.defaultRoute);
        field.closest("fieldset").disabled = inherit.checked;
      };
      inherit.onchange = follow;
      follow();
    }
  }
  const refreshStage = () => {
    const version = Number($("#stage-version")?.value || s.version),
      selected = $("#skill-ref")?.value || s.selected;
    const gate = s.instructions?.[version] || s.gate;
    const titleEl = $(".stage-inspector-head h2");
    if (titleEl) titleEl.textContent = `${s.name} Bot · v${version}`;
    const ruleEl = $("#stage-rule");
    if (ruleEl) ruleEl.textContent = gate;
    const children = s.children.map((n) => ({
      ...n,
      skills: s.instructions
        ? [
            n.skills[0],
            ...(version === 2
              ? [{ filename: `${key}-review-v2.md`, version: 2, text: gate.slice(s.instructions[1].length + 1) }]
              : []),
          ]
        : n.skills,
    }));
    const listEl = $("#node-list");
    if (listEl) listEl.innerHTML = nodeList({ ...s, children, selected }, calls, "run");
  };
  if ($("#stage-version")) $("#stage-version").onchange = refreshStage;
  if ($("#skill-ref")) $("#skill-ref").onchange = refreshStage;
}

function dagBotIcon(stage, codeOnly) {
  const bot = (ui.bots || []).find((item) => stage.botId
    ? item.bot_id === stage.botId && item.version === stage.version
    : item.stage_id === stage.id && item.profile === specOf(current() || {})?.execution_profile_id);
  return (bot && window.botAvatarHtml?.(bot, 16)) || icon(codeOnly ? "code" : "bot");
}

function graph(w) {
  const c = specOf(w),
    g = graphOf(w),
    ss = stagesFor(g),
    llo = isLlo(w),
    legacy = !g.stages || groupOf(w) === "local",
    flex = groupOf(w) === FLEX,
    d = ev(w, "dispatch").at(-1),
    r = lastCheck(w),
    v = ev(w, "verification").at(-1),
    complete = ["archived", "exported"].includes(w.status),
    failed = w.status === "no_winner",
    waitingApproval = w.status === "waiting_approval",
    blocked = held(w) || w.status === "blocked",
    active = w.draft
      ? "contract"
      : isLocalRun(w)
        ? complete || w.status === "cancelled"
          ? ""
          : w.status === "blocked"
            ? blockedOf(w)?.phase || "preflight"
            : w.status === "waiting_approval"
              ? "result"
              : w.status === "verifying"
                ? "verify"
                : w.status === "baseline_ready"
                  ? "agent_exec"
                  : "preflight"
        : ["prepared", "unknown", "queued"].includes(d?.state)
          ? d.request?.verify
            ? "verify"
            : d.state === "queued"
              ? "candidate"
              : "reference"
          : complete
            ? ""
            : waitingApproval
              ? "archive"
              : w.status === "verifying"
                ? "verify"
                : failed
                  ? "compare"
                  : llo
                    ? "candidate"
                    : !flex && !ev(w, "baseline").length
                      ? "reference"
                      : w.trials.length
                        ? "feedback"
                        : "initial";
  const oldDone = {
    contract: !!w.contract,
    reference: llo ? !!r : flex ? !!w.trials.length : !!ev(w, "baseline").length,
    initial: !!w.candidates.length,
    candidate: llo ? !!r : !!w.trials.length,
    feedback: w.search_generation > 1,
    compare: llo ? !!r : !!w.trials.length,
    verify: llo ? ev(w, "regression_check").at(-1)?.passed : v?.passed,
    archive: complete,
    diagnose: ev(w, "model_call").some((m) => m.stage === "diagnose" && m.status === "ok"),
  };

  // Build full edge list including explicit nextAttempt feedback loop if present
  const baseEdges = (g.edges || []).slice();
  const loopPairs = [];
  if (g.nextAttempt && Array.isArray(g.nextAttempt) && g.nextAttempt.length === 2) {
    const fromIdx = ss.findIndex((s) => s.id === g.nextAttempt[0]);
    const toIdx = ss.findIndex((s) => s.id === g.nextAttempt[1]);
    if (fromIdx >= 0 && toIdx >= 0) loopPairs.push([fromIdx, toIdx]);
  }
  const layout = computeTopologicalDagLayout(ss, [...baseEdges, ...loopPairs]);
  const { width, height, points } = layout;

  const rows = ss.map((s) => {
    const calls = (w.calls || []).filter((record) => record.stage === s.id),
      actual = calls.filter((record) => record.node !== "review@1"),
      last = actual.at(-1),
      route = routeOf(w, s.id),
      codeOnly = isCodeOnlyStage(s),
      dependencyBlocked = s.parents.some((parent) => {
        const parentCalls = (w.calls || []).filter(
          (record) => record.stage === parent.id && record.node !== "review@1",
        );
        return legacy ? false : parentCalls.at(-1)?.ok === false;
      });
    const state =
      last?.ok === false
        ? "bad"
        : s.id === active
          ? failed
            ? "bad"
            : blocked || d?.state === "unknown"
              ? "blocked"
              : waitingApproval
                ? "pending"
                : "now"
          : (s.id === "contract" && !!w.contract) || (legacy ? oldDone[s.id] : actual.length)
            ? "done"
            : dependencyBlocked
              ? "blocked"
              : "idle";
    const kid = s.attachedNode || s.children.find((node) => node.ref === s.selected) || s.children[0];
    return {
      id: s.id,
      state,
      calls,
      codeOnly,
      actor: codeOnly
        ? "强代码约束"
        : route?.model || last?.actor || (s.id === "diagnose" ? "可选 Agent" : "内置策略"),
      caption: s.attachedNode
        ? `固化技能 · ${s.attachedNode.title} v${s.attachedNode.version}`
        : s.id === "candidate" && llo
          ? `${specOf(w).workload.tests.length} 个测试模块`
          : s.id === "static" && calls.length > 1
            ? `离线 lowering · 本次 ${calls.length - 1} 次`
            : kid && kid.name !== s.name
              ? `${kid.name} v${kid.version}`
              : s.gate,
      dependency: s.requires?.length
        ? `依赖：${s.requires.map((id) => ss.find((stage) => stage.id === id)?.name || id).join("、")}`
        : "",
    };
  });

  const lines = (g.edges || [])
    .map(([i, j]) => {
      if (!points[i] || !points[j]) return "";
      const { d: path, cls } = autoDagEdgePath(i, j, layout, false);
      const edgeClass = [rows[i]?.state || "idle", cls].filter(Boolean).join(" ");
      return `<path d="${path}" class="${edgeClass}" marker-end="url(#${cls === "loop" ? "arr-loop" : "arr"})"/>`;
    })
    .join("");

  const loopSvg = loopPairs
    .map(([i, j]) => {
      const conn = autoDagEdgePath(i, j, layout, false);
      return `<path class="loop" d="${conn.d}" marker-end="url(#arr-loop)"/>${svgEdgeLabel(conn.mid[0], conn.mid[1], "下轮回环")}`;
    })
    .join("");

  // Controlled Bot-to-Bot delegation edges (dashed accent)
  const delegateEdges = [];
  for (let i = 0; i < ss.length; i++) {
    if (rows[i].codeOnly) continue;
    const botMeta = (ui.bots || []).find((b) => b.stage_id === ss[i].id && b.profile === c?.execution_profile_id);
    const targets = ss[i].callable_bots || botMeta?.callable_bots || [];
    for (const cid of targets) {
      const targetStageId = cid.includes("-") ? cid.split("-").slice(1).join("-") : cid;
      const j = ss.findIndex((st) => st.id === targetStageId || st.botId === cid);
      if (j >= 0 && j !== i && !baseEdges.some(([a, b]) => a === i && b === j)) {
        delegateEdges.push([i, j]);
      }
    }
  }
  const delegateSvg = delegateEdges
    .map(([i, j]) => {
      const conn = autoDagEdgePath(i, j, layout, true);
      return `<path class="delegate" d="${conn.d}" marker-end="url(#arr-delegate)"/>`;
    })
    .join("");

  const done = rows.filter((row) => row.state === "done").length,
    next = rows.find((row) => row.id === active),
    nextSummary = complete ? "已完成 · 查看验收证据" : taskNext(w);

  const selectedStageId =
    ui.node === false
      ? null
      : ui.node && ss.some((s) => s.id === ui.node)
        ? ui.node
        : active && ss.some((s) => s.id === active)
          ? active
          : ss[0]?.id || null;
  if (ui.node == null && selectedStageId) ui.node = selectedStageId;
  const inspectorHtml = selectedStageId ? renderStageInspectorPanel(w, selectedStageId) : "";

  // Dynamically invited roundtable members displayed cleanly without mutating template dependsOn
  const dynamicMembers = (ui.runLive?.[w.work_id]?.roundtable || []).filter((m) => m.source !== "template");

  return `<div class="studio-shell ${inspectorHtml ? "has-inspector" : ""}">
    <section class="studio" aria-labelledby="graph-title">
      <div class="stagebar">
        <strong id="graph-title">${profileIcon(groupOf(w))}${esc(g.name)}</strong>
        <span class="ver-pill">v${g.version}</span>
        <span class="stagebar-hint">${w.draft ? "点击 Bot 在右侧查看灵魂、技能与模型配置" : `${done} / ${ss.length} Bot 完成 · 点击任意 Bot 查看记录`}</span>
        <div class="zoom-group">
          <button type="button" data-zoom="-1" aria-label="缩小工作图">−</button>
          <button type="button" data-zoom="0">适应</button>
          <button type="button" data-zoom="1" aria-label="放大工作图">+</button>
        </div>
      </div>
      <div class="graph-legend" aria-label="Bot 拓扑图例">
        <span class="is-fixed"><i></i>固定模板边</span>
        <span class="is-delegate"><i></i>Bot 受控唤起</span>
        <span class="is-done"><i></i>已完成</span>
        <span class="is-now"><i></i>当前 Bot</span>
        <span class="is-pending"><i></i>待验收</span>
        <span class="is-failed"><i></i>失败</span>
        ${loopPairs.length ? '<span class="is-loop"><i></i>下轮回环</span>' : ""}
      </div>
      <div class="viewport">
        <div class="extent">
          <div class="map" data-width="${width}" style="width:${width}px;height:${height}px">
            <svg viewBox="0 0 ${width} ${height}" aria-hidden="true">
              <defs>
                <marker id="arr" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><polygon points="0 0,6 3,0 6" fill="var(--border-strong)"/></marker>
                <marker id="arr-loop" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><polygon points="0 0,6 3,0 6" fill="var(--ctp-mauve)"/></marker>
                <marker id="arr-delegate" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><polygon points="0 0,6 3,0 6" fill="var(--ctp-mauve)"/></marker>
              </defs>
              ${lines}
              ${loopSvg}
              ${delegateSvg}
            </svg>
            ${ss
              .map((s, i) => {
                const [x, y] = points[i] || [16, 20],
                  { state, calls, codeOnly, actor, caption, dependency } = rows[i];
                const status =
                  state === "now"
                    ? s.id === "contract"
                      ? "待审"
                      : "运行中"
                    : state === "pending"
                      ? "待验收"
                      : state === "bad"
                        ? "失败"
                        : state === "blocked"
                          ? held(w)
                            ? "待连接"
                            : "阻塞"
                          : state === "done"
                            ? "完成"
                            : "待命";
                const num = String(i + 1).padStart(2, "0");
                const isSel = selectedStageId === s.id;
                return `<button type="button" data-node="${esc(s.id)}" class="stage ${state} ${codeOnly ? "is-code-only" : "is-agent"} ${isSel ? "is-selected" : ""}" style="left:${x}px;top:${y}px" aria-pressed="${isSel}" aria-label="${esc(`${s.name} Bot，${status}，${dependency || caption}`)}">
                  <span class="stage-head"><span class="stage-num">${num}</span>${dagBotIcon(s, codeOnly)}<b>${esc(s.name)}</b><em>${status}</em></span>
                  <span class="stage-body" title="${esc(caption)}">${esc(caption)}</span>
                  <span class="stage-foot">${icon(codeOnly ? "code" : "bolt")}<small>${esc(actor)}</small><i>v${s.version} · 本次 ${calls.length} 次</i></span>
                  <small class="dependency">${esc(dependency)}</small>
                </button>`;
              })
              .join("")}
          </div>
        </div>
      </div>
      ${
        dynamicMembers.length
          ? `<div class="dag-dynamic-strip">
              <span>${icon("users")} 动态拉群成员（不改变模板固定依赖）：</span>
              ${dynamicMembers
                .map(
                  (m) =>
                    `<span class="rt-member is-dynamic">${icon(m.execution_mode === "code_only" ? "code" : "bot")}<b>${esc(m.name)}</b><span class="rt-source-tag is-dynamic">${esc(m.source)}</span></span>`,
                )
                .join("")}
            </div>`
          : ""
      }
      <div class="graph-next">
        <strong>${icon("arrow")} ${esc(nextSummary)}</strong>
        <span>${next?.dependency ? esc(next.dependency) : selectedStageId ? "已在右侧打开 Bot 检查器" : "点击任意 Bot 查看详情"}</span>
      </div>
    </section>
    ${inspectorHtml}
  </div>`;
}

// The workbench renders one studio at a time. Retain the camera, not the old DOM,
// when a progress refresh or inspector selection replaces the canvas.
let dagCanvas;
function fitMap() {
  const view = $(".studio .viewport, .mini-dag-box[data-structured] .viewport");
  if (view && view === dagCanvas?.view) return;
  dagCanvas?.observer.disconnect();
  if (!view) {
    dagCanvas = null;
    return;
  }
  const mini = view.classList.contains("mini-dag-viewport");
  const key = mini ? ui.structuredTpl : ui.view === "detail" ? `work:${ui.id}` : ui.templateDraft;
  const camera = dagCanvas?.key === key ? dagCanvas.camera : { auto: true };
  let map = view.querySelector(".map");
  const group = view.closest(".studio, .mini-dag-box").querySelector(".zoom-group");
  const clamp = (v, min, max) => Math.min(max, Math.max(min, v));
  const fit = () => Math.min(1, (view.clientWidth - 12) / map.offsetWidth, (view.clientHeight - 12) / map.offsetHeight);
  const paint = () => {
    if (view.clientWidth <= 12 || view.clientHeight <= 12) return;
    if (camera.auto) {
      camera.z = fit();
      camera.x = (view.clientWidth - map.offsetWidth * camera.z) / 2;
      camera.y = (view.clientHeight - map.offsetHeight * camera.z) / 2;
    }
    const { x, y, z } = camera;
    map.style.transform = `translate(${x}px, ${y}px) scale(${z})`;
    group.querySelector('[data-zoom="0"]').textContent = `适应 · ${Math.round(100 * z)}%`;
  };
  function zoom(step, x = view.clientWidth / 2, y = view.clientHeight / 2) {
    camera.auto = step === 0;
    if (!camera.auto) {
      const z = clamp(camera.z * 1.2 ** step, Math.min(0.3, fit()), 2);
      // Keep the same world point under the cursor on both axes.
      camera.x = x - (x - camera.x) * z / camera.z;
      camera.y = y - (y - camera.y) * z / camera.z;
      camera.z = z;
    }
    paint();
  }
  view.addEventListener("wheel", (event) => {
    if (!event.ctrlKey || !event.deltaY) return;
    event.preventDefault();
    const rect = view.getBoundingClientRect();
    const pixels = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? view.clientHeight : 1);
    zoom(clamp(-pixels / 100, -2, 2), event.clientX - rect.left - view.clientLeft,
      event.clientY - rect.top - view.clientTop);
  }, { passive: false });
  let drag;
  view.onpointerdown = (event) => {
    if (event.button !== 0 || !event.isPrimary || event.target.closest("button")) return;
    drag = { id: event.pointerId, x: event.clientX - camera.x, y: event.clientY - camera.y };
    view.setPointerCapture(event.pointerId);
  };
  view.onpointermove = (event) => {
    if (drag?.id !== event.pointerId) return;
    camera.auto = false;
    camera.x = clamp(event.clientX - drag.x, 36 - map.offsetWidth * camera.z, view.clientWidth - 36);
    camera.y = clamp(event.clientY - drag.y, 36 - map.offsetHeight * camera.z, view.clientHeight - 36);
    paint();
  };
  view.onlostpointercapture = () => (drag = null);
  view.onfocusin = (event) => {
    if (!event.target.matches(".stage:focus-visible")) return;
    const rect = view.getBoundingClientRect(), card = event.target.getBoundingClientRect();
    if (card.left < rect.left || card.right > rect.right || card.top < rect.top || card.bottom > rect.bottom) {
      camera.auto = false;
      camera.x += rect.left + (rect.width - card.width) / 2 - card.left;
      camera.y += rect.top + (rect.height - card.height) / 2 - card.top;
      paint();
    }
  };
  const observer = new ResizeObserver(paint);
  dagCanvas = { key, view, camera, observer, zoom, refresh() {
    map = view.querySelector(".map");
    paint();
  } };
  view.title = "Ctrl + 滚轮缩放，拖动空白处平移";
  observer.observe(view);
  paint();
  if (mini) {
    // Local navigation only: do not enter the global action/busy-button path.
    view.onclick = (event) => {
      const card = event.target.closest("[data-struct-node]");
      if (!card) return;
      event.stopPropagation();
      const idx = Number(card.dataset.structNode);
      ui.structuredTpl.selectedId = ui.structuredTpl.bots[idx].id;
      highlightStructured();
      const input = $(`[data-struct-row="${idx}"] .struct-id-input`);
      input.focus({ preventScroll: true });
      input.scrollIntoView({ block: "nearest", inline: "nearest" });
    };
    if (ui.structuredTpl.addIndex != null) $("#struct-add-bot").selectedIndex = ui.structuredTpl.addIndex;
    highlightStructured();
  }
}

function nodeList(s, calls, countScope = "template") {
  const prefix = countScope === "run" ? "本次" : "累计复用";
  return (s.children || [])
    .map((n) => {
      const skillFiles = n.skills || [{ filename: n.filename, version: n.version, text: n.skill }];
      const cnt = calls.filter((r) => r.node === n.ref).length;
      return `<details class="skill" ${s.children.length === 1 || n.ref === s.selected ? "open" : ""}><summary>${icon("layers")}<span>${esc(n.name)}</span><small>Bot v${n.version} · ${prefix} ${cnt} 次</small></summary><p>${esc(n.skill)}</p><small>${esc(n.source)}</small>${skillFiles.map((file) => `<details class="skill-file"><summary>${icon("markdown")} ${esc(file.filename)} · v${file.version}</summary><pre>${esc(file.text)}</pre></details>`).join("")}</details>`;
    })
    .join("");
}

function ensureTemplateDraft(p, entry) {
  const ver = entry.graph.version;
  if (
    ui.templateDraft &&
    ui.templateDraft.profile === p &&
    ui.templateDraft.baseVersion === ver
  ) {
    return ui.templateDraft;
  }
  const preset = entry.preset || {};
  const stageVersions = {};
  const choices = {};
  for (const s of entry.graph.stages || []) {
    stageVersions[s.id] = s.version;
    if (s.selected) choices[s.id] = s.selected;
  }
  const attached = (entry.graph.stages || []).find((s) => s.attachedNode);
  ui.templateDraft = {
    profile: p,
    baseVersion: ver,
    label: entry.label || "",
    note: entry.note || "",
    stageVersions,
    choices,
    nodeId: preset.nodeId || attached?.attachedNode?.id || "",
    nodeStage: preset.nodeStage || attached?.id || "",
    suite: preset.suite || (p === ADAPT ? "compat" : p === LLO ? "acceptance" : ""),
    baseBranch: preset.baseBranch || (p === FLEX ? "perf/flex" : ""),
    speedup: preset.targetRatio ? Number((1 / preset.targetRatio).toFixed(4)) : 1.02,
    minRooflinePct: preset.minRooflinePct ?? 40,
    maxTrials: preset.maxTrials ?? 3,
    dirty: false,
  };
  return ui.templateDraft;
}

function buildEffectiveTemplateGraph(entry, draft) {
  const allNodes = latestAssets().filter((a) => a.kind === "node" && a.profile === draft.profile);
  const pickedNode = allNodes.find((a) => a.id === draft.nodeId) || null;
  const stages = (entry.graph.stages || []).map((s) => {
    const version = Number(draft.stageVersions?.[s.id] || s.version);
    const gate = s.instructions?.[String(version)] || s.gate;
    const selected = s.selected ? draft.choices?.[s.id] || s.selected : null;
    const attachedNode =
      draft.nodeId && draft.nodeStage === s.id
        ? pickedNode || s.attachedNode
        : null;
    const children = (s.children || []).map((n) => ({
      ...n,
      skills: s.instructions
        ? [
            n.skills[0],
            ...(version === 2
              ? [{ filename: `${s.id}-review-v2.md`, version: 2, text: gate.slice(s.instructions["1"].length + 1) }]
              : []),
          ]
        : n.skills,
    }));
    return { ...s, version, gate, selected, attachedNode, children };
  });
  return { ...entry.graph, stages };
}

function templateView() {
  const studioMode = ui.tplMode || "browse";
  const allProfiles = [FLEX, LLO, ADAPT];
  if (ui.templates.catalog.some((e) => e.profile === PROTON)) allProfiles.push(PROTON);
  if (ui.templates.catalog.some((e) => e.profile === "custom-bot-dag")) {
    allProfiles.push("custom-bot-dag");
  }
  const p = allProfiles.includes(ui.templateProfile) ? ui.templateProfile : FLEX,
    entries = ui.templates.catalog.filter((e) => e.profile === p);
  const entry = entries.find((e) => e.graph.version === ui.templateVersion) || entries[0];

  const topHeader = `<div class="template-title">
      <div>
        <h1>模板工作室</h1>
        <p class="sub">固定 Bot 拓扑编排中心：支持从内置/派生模板微调、自然语言 Prompt 生成，或直接从 Bot 库结构化连线编排。</p>
      </div>
      <div class="template-actions">
        <div class="seg" role="tablist" aria-label="模板创建与浏览模式">
          <button type="button" role="tab" aria-selected="${studioMode === "browse"}" data-tpl-mode="browse">${icon("fork")}模板库与编排</button>
          <button type="button" role="tab" aria-selected="${studioMode === "prompt"}" data-tpl-mode="prompt">${icon("prompt")}Prompt 生成模板</button>
          <button type="button" role="tab" aria-selected="${studioMode === "structured"}" data-tpl-mode="structured">${icon("sliders")}结构化编排模板</button>
        </div>
      </div>
    </div>`;

  if (studioMode === "prompt") {
    return `<section class="page templates-page">${topHeader}${renderPromptTemplateBuilder()}</section>`;
  }
  if (studioMode === "structured") {
    if (!ui.structuredTpl && entry?.structured) ui.structuredTpl = structuredStateFromEntry(entry);
    if (!ui.structuredTpl) {
      const state = ensureStructuredBuilderState();
      // Different Bot profiles may share a stage key. Seed a unique instance chain.
      state.bots.forEach((row, idx, rows) => {
        const base = row.id;
        let suffix = 2;
        while (rows.slice(0, idx).some((other) => other.id === row.id)) row.id = `${base}_${suffix++}`;
        row.dependsOn = idx ? [rows[idx - 1].id] : [];
      });
    }
    return `<section class="page templates-page">${topHeader}${renderStructuredTemplateBuilder()}</section>`;
  }

  const tabs = `<nav class="tabs template-tabs" aria-label="业务模板切换">${allProfiles.map((id) =>
    `<button data-template="${id}" class="${p === id ? "active" : ""}">${profileIcon(id)}<span><b>${business(id)}</b><small>${ui.templates.catalog.filter((e) => e.profile === id).length} 个版本</small></span></button>`,
  ).join("")}</nav>`;
  if (p === PROTON) return protonTemplate(topHeader, tabs);
  const draft = ensureTemplateDraft(p, entry);
  const g = buildEffectiveTemplateGraph(entry, draft);
  const ss = stagesFor(g);
  const selectedId =
    ui.templateStage && ss.some((s) => s.id === ui.templateStage)
      ? ui.templateStage
      : ss[0]?.id || null;
  ui.templateStage = selectedId;
  const activeStage = ss.find((s) => s.id === selectedId) || ss[0];

  const metric =
    p === FLEX
      ? [
          ["主指标", "Kernel P50", "16 组主核耗时总和", "cpu"],
          ["验收门槛", "Speedup + Roofline", "双门槛同时通过", "shield"],
          ["执行环境", "TPU v6e-1", "Host / TPU 分开记录", "monitor"],
        ]
      : p === LLO
        ? [
            ["主指标", "回归通过率", "错误、失败、跳过均阻断", "shield"],
            ["验收门槛", "221 / 221", "独立目录复跑一致", "check"],
            ["证据来源", "Git 快照", "按提交固定用例清单", "git"],
          ]
        : p === ADAPT
          ? [
              ["主指标", "接口兼容率", "printer / plugin / HLO 关联", "plug"],
              ["验收门槛", "44 / 44", "初跑与复跑一致", "check"],
              ["工作方式", "隔离分支", "不改用户主分支", "git"],
            ]
          : [
              ["编排类型", "自定义 Bot DAG", "结构化 / Prompt 生成", "bot"],
              ["Bot 数量", `${ss.length} 个`, "已通过无环与强代码校验", "fork"],
              ["验收门禁", `${ss.filter((x) => x.gateMode && x.gateMode !== "none").length} 处`, "支持人工审阅与驳回重跑", "gate"],
            ];
  const taskCount = ui.works.filter((w) => groupOf(w) === p).length;
  const usage = ui.works.filter((w) => groupOf(w) === p).flatMap((w) => w.calls || []);

  const baseEdges = (g.edges || []).slice();
  const loopPairs = [];
  if (g.nextAttempt && Array.isArray(g.nextAttempt) && g.nextAttempt.length === 2) {
    const fromIdx = ss.findIndex((s) => s.id === g.nextAttempt[0]);
    const toIdx = ss.findIndex((s) => s.id === g.nextAttempt[1]);
    if (fromIdx >= 0 && toIdx >= 0) loopPairs.push([fromIdx, toIdx]);
  }
  const layout = computeTopologicalDagLayout(ss, [...baseEdges, ...loopPairs]);
  const { width, height, points } = layout;

  const tplLines = baseEdges
    .map(([i, j]) => {
      if (!points[i] || !points[j]) return "";
      const { d: path, cls } = autoDagEdgePath(i, j, layout, false);
      const changed =
        ss[i].version !== entry.graph.stages[i]?.version ||
        ss[i].selected !== entry.graph.stages[i]?.selected ||
        ss[i].attachedNode?.id !== entry.graph.stages[i]?.attachedNode?.id;
      return `<path d="${path}" class="${changed ? "now" : "blueprint"} ${cls}" marker-end="url(#arr)"/>`;
    })
    .join("");
  const extraSvg = loopPairs
    .map(([i, j]) => {
      const conn = autoDagEdgePath(i, j, layout, false);
      return `<path class="loop" d="${conn.d}" marker-end="url(#arr-loop)"/>${svgEdgeLabel(conn.mid[0], conn.mid[1], "下轮回环")}`;
    })
    .join("");

  const compatibleNodes = latestAssets().filter(
    (a) => a.kind === "node" && a.profile === p && a.verified,
  );
  const compatStages = p === FLEX ? ["initial", "feedback"] : ["candidate"];
  const isNodeStage = activeStage && compatStages.includes(activeStage.id);
  const suites = Object.entries(ui.templates.regression?.suites || {}).filter(
    ([k]) => (p === ADAPT) === (k === "compat"),
  );
  const stageUsageCalls = ui.works
    .filter((w) => groupOf(w) === p && graphOf(w).version === entry.graph.version)
    .flatMap((w) => (w.calls || []).filter((c) => c.stage === activeStage?.id));

  const templateInspector = activeStage
    ? `<aside class="stage-inspector" aria-label="模板 Bot 编辑器">
        <div class="stage-inspector-head">
          ${icon(isCodeOnlyStage(activeStage) ? "code" : "bot")}
          <h2>${esc(activeStage.name)} Bot · v${activeStage.version}</h2>
          ${draft.dirty ? '<span class="dirty-pill">已修改</span>' : ""}
        </div>
        <div class="stage-inspector-body">
          <div class="stage-meta-row">
            ${botModeBadge(isCodeOnlyStage(activeStage) ? "code_only" : "agent")}
            <span class="meta-chip">${icon("clock")}累计复用 ${stageUsageCalls.length} 次</span>
          </div>
          <div class="stage-meta-row">
            ${entry.structured ? `<span class="meta-chip">实例：${esc(activeStage.id)} · ${esc(gateModeLabel(activeStage.gateMode))}</span>` : ""}
            <span class="meta-chip">${icon("fork")}上游依赖：${activeStage.parents.map((t) => esc(entry.structured ? t.id : t.name)).join("、") || "无（起点）"}</span>
          </div>
          ${
            activeStage.instructions
              ? `<label>Bot 版本<select data-tpl-stage-ver="${esc(activeStage.id)}">${activeStage.versions.map((v) => choiceOption(v, v === 2 ? "v2 · 含交接审查增强" : "v1 · 基础门禁", activeStage.version)).join("")}</select></label>`
              : ""
          }
          <p class="stage-rule">${esc(activeStage.gate)}</p>
          ${
            activeStage.selected
              ? `<label>策略技能版本<select data-tpl-choice="${esc(activeStage.id)}">${activeStage.children.map((n) => choiceOption(n.ref, `${n.name} · v${n.version}`, activeStage.selected)).join("")}</select></label>`
              : ""
          }
          ${
            isNodeStage && !entry.structured
              ? `<label>绑定固化技能包${compatibleNodes.length ? "" : "（暂无已归档技能包）"}<select data-tpl-node="${esc(activeStage.id)}" ${compatibleNodes.length ? "" : "disabled"}><option value="">不绑定经验技能包</option>${compatibleNodes.map((n) => choiceOption(n.id, `${n.title} · v${n.version}`, draft.nodeStage === activeStage.id ? draft.nodeId : "")).join("")}</select></label>`
              : ""
          }
          <h3>灵魂、技能与约束</h3>
          <div>${nodeList(activeStage, stageUsageCalls, "template")}</div>
          ${attachedPreview(activeStage.attachedNode)}
        </div>
        <div class="stage-inspector-foot">
          ${draft.dirty ? `<button type="button" data-action="reset-tpl-draft">重置修改</button>` : ""}
          ${
            entry.structured
              ? `<button type="button" class="primary" data-tpl-mode="structured" data-edit-structured="${entry.graph.version}">${icon("sliders")}在结构化编辑器中修改</button>`
              : `<button type="button" class="primary" data-action="save-tpl-direct">${icon("fork")}${draft.dirty ? "保存为新版本" : "另存派生版本"}</button>`
          }
        </div>
      </aside>`
    : "";

  return `<section class="page templates-page">
    ${topHeader}
    ${tabs}
    ${stats([
      ...metric,
      ["累计任务与复用", `${taskCount}`, `累计复用 ${usage.length} 次 Bot 调用`, "stack"],
    ])}
    <div class="template-head">
      <div>
        <h2>Bot 模板版本目录</h2>
        <small>${entries.length} 个版本 · 当前查看 v${entry.graph.version}${entry.label ? " · " + esc(entry.label) : ""} · ${entry.structured ? "结构化编排" : entry.preset ? `派生自 v${entry.derivedFrom}` : "官方内置"}</small>
      </div>
      <label>查看版本<select id="template-version">${entries.map((e) => choiceOption(e.graph.version, `v${e.graph.version}${e.label ? " · " + e.label : ""} · ${e.graph.stages.length} Bot`, entry.graph.version)).join("")}</select></label>
      ${
        !entry.structured
          ? `<span id="tpl-dirty-pill" class="dirty-pill" ${draft.dirty ? "" : "hidden"}>${icon("edit")}有未保存修改</span>
             <button id="tpl-top-save" type="button" data-action="save-tpl-direct" ${draft.dirty ? 'class="primary"' : ""}>${icon("fork")}${draft.dirty ? "保存为新版本" : "另存派生版本"}</button>
             <button class="${draft.dirty ? "" : "primary"}" data-run="${p}" data-version="${entry.graph.version}">${icon("plus")}从模板新建任务</button>`
          : `<button type="button" class="primary" data-tpl-mode="structured" data-new-structured="${esc(entry.domain)}">${icon("plus")}新建结构化模板</button>`
      }
      ${entry.sourceWork && byId(entry.sourceWork)?.draft ? `<button data-template-edit="${esc(entry.sourceWork)}">${icon("edit")}打开源草稿</button>` : ""}
    </div>
    <div class="workflow-variants">${entries
      .map((e) => {
        const countTasks = ui.works.filter(
          (w) => groupOf(w) === p && graphOf(w).version === e.graph.version,
        ).length;
        const attached = (e.graph.stages || []).find((s) => s.attachedNode)?.attachedNode;
        return `<button class="workflow-variant ${e.graph.version === entry.graph.version ? "active" : ""}" data-template-version="${e.graph.version}">
          <div class="workflow-variant-top"><span>${e.structured ? "结构化 Bot DAG" : e.preset ? "本地派生" : "官方内置"}</span><span>v${e.graph.version}</span></div>
          <strong>${esc(e.label || e.graph.name)}</strong>
          <small>${e.graph.stages.length} 个 Bot · ${countTasks} 个任务${attached ? " · 含技能包" : ""}</small>
        </button>`;
      })
      .join("")}</div>

    <div id="tpl-dirty-banner" class="template-editor-banner" ${draft.dirty && !entry.structured ? "" : "hidden"}><span>${icon("edit")} 你正在编辑 <b>v${entry.graph.version}</b> 的工作副本，保存后将生成新的不可变模板版本（不影响已冻结任务）。</span><div class="actions"><button type="button" data-action="reset-tpl-draft">放弃修改</button><button type="button" class="primary" data-action="save-tpl-direct">${icon("check")}保存为新版本</button></div></div>

    ${
      !entry.structured
        ? `<div class="template-defaults-grid" aria-label="模板默认合同参数">
            <label>新版本名称（可选）<input type="text" maxlength="60" placeholder="例如：高 Roofline 5 轮探索" data-tpl-field="label" value="${esc(draft.label)}"></label>
            ${
              p === FLEX
                ? `<label>默认加速倍数<input type="number" min="1.0001" step="0.01" data-tpl-field="speedup" value="${esc(draft.speedup)}"></label>
                   <label>默认 Roofline (%)<input type="number" min="0" max="100" step="1" data-tpl-field="minRooflinePct" value="${esc(draft.minRooflinePct)}"></label>
                   <label>默认尝试预算 (1–7)<input type="number" min="1" max="7" step="1" data-tpl-field="maxTrials" value="${esc(draft.maxTrials)}"></label>`
                : `<label>默认验收范围<select data-tpl-field="suite">${suites
                    .map(([k, v]) =>
                      choiceOption(
                        k,
                        `${{ compat: "JAX 与后端插件", anchors: "核心样例", extended: "扩展解析", acceptance: "调用身份、门禁与指标" }[k]} (${v.length} 模块)`,
                        draft.suite,
                      ),
                    )
                    .reverse()
                    .join("")}</select></label>`
            }
            <label>版本备注（可选）<input type="text" maxlength="300" placeholder="记录策略变更意图" data-tpl-field="note" value="${esc(draft.note)}"></label>
          </div>`
        : ""
    }

    <div class="studio-shell has-inspector">
      <section class="studio" aria-labelledby="tpl-graph-title">
        <div class="stagebar">
          <strong id="tpl-graph-title">${profileIcon(p)}${esc(entry.label || g.name)}</strong>
          <span class="ver-pill">v${entry.graph.version}${draft.dirty ? " → 编辑中" : ""}</span>
          <span class="stagebar-hint">点击任意 Bot 在右侧切换版本、策略或查看灵魂与约束</span>
          <div class="zoom-group">
            <button type="button" data-zoom="-1" aria-label="缩小工作图">−</button>
            <button type="button" data-zoom="0">适应</button>
            <button type="button" data-zoom="1" aria-label="放大工作图">+</button>
          </div>
        </div>
        <div class="graph-legend" aria-label="模板拓扑图例">
          <span class="is-fixed"><i></i>固定模板边</span>
          <span class="is-now"><i></i>当前已修改</span>
          <span class="is-attached"><i></i>已绑定技能包</span>
          ${loopPairs.length ? '<span class="is-loop"><i></i>下轮回环</span>' : ""}
        </div>
        <div class="viewport">
          <div class="extent">
            <div class="map" data-width="${width}" style="width:${width}px;height:${height}px">
              <svg viewBox="0 0 ${width} ${height}" aria-hidden="true">
                <defs>
                  <marker id="arr" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><polygon points="0 0,6 3,0 6" fill="var(--border-strong)"/></marker>
                  <marker id="arr-loop" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><polygon points="0 0,6 3,0 6" fill="var(--ctp-mauve)"/></marker>
                </defs>
                ${tplLines}
                ${extraSvg}
              </svg>
              ${ss
                .map((s, i) => {
                  const [x, y] = points[i] || [16, 20];
                  const orig = entry.graph.stages[i];
                  const isChanged =
                    s.version !== orig?.version ||
                    s.selected !== orig?.selected ||
                    s.attachedNode?.id !== orig?.attachedNode?.id;
                  const isSel = s.id === selectedId;
                  const codeOnly = isCodeOnlyStage(s);
                  const kid =
                    s.attachedNode ||
                    s.children.find((n) => n.ref === s.selected) ||
                    s.children[0];
                  const cap = entry.structured
                    ? `${s.id} · ${gateModeLabel(s.gateMode)}`
                    : s.attachedNode
                      ? `技能包 · ${s.attachedNode.title} v${s.attachedNode.version}`
                      : kid && kid.name !== s.name
                        ? `${kid.name} v${kid.version}`
                        : s.gate;
                  const tplState = isChanged ? "now" : s.attachedNode ? "attached" : "blueprint";
                  return `<button type="button" data-tpl-stage="${esc(s.id)}" class="stage ${tplState} ${codeOnly ? "is-code-only" : "is-agent"} ${isSel ? "is-selected" : ""}" style="left:${x}px;top:${y}px" aria-pressed="${isSel}">
                    <span class="stage-head"><span class="stage-num">${String(i + 1).padStart(2, "0")}</span>${dagBotIcon(s, codeOnly)}<b>${esc(s.name)}</b><em>${isChanged ? "已改" : s.attachedNode ? "含技能包" : "v" + s.version}</em></span>
                    <span class="stage-body" title="${esc(cap)}">${esc(cap)}</span>
                    <span class="stage-foot">${icon(codeOnly ? "code" : "bot")}<small>${codeOnly ? "强代码约束" : "Agent 驱动"}</small><i>v${s.version}</i></span>
                  </button>`;
                })
                .join("")}
            </div>
          </div>
        </div>
        <div class="graph-next">
          <strong>${icon("fork")} ${g.nextAttempt ? "比较性能达标进入独立验收；未达标则经调整方案回环至静态筛选" : "冻结合同后按拓扑顺序执行，强代码 Bot 严格把控验收门禁"}</strong>
          <span>${entry.note ? esc(entry.note) : `${ss.length} 个 Bot`}</span>
        </div>
      </section>
      ${templateInspector}
    </div>

    <div class="template-step-list">
      <h3>全部 Bot 成员与灵魂、技能明细</h3>
      ${ss
        .map(
          (s, i) =>
            `<details class="template-step" ${i === 0 ? "open" : ""}><summary><span class="step-index">${String(i + 1).padStart(2, "0")}</span>${icon(isCodeOnlyStage(s) ? "code" : "bot")}<span>${esc(s.name)} Bot</span>${botModeBadge(isCodeOnlyStage(s) ? "code_only" : "agent")}<small>Bot v${s.version}${s.selected ? ` · 选用 ${esc(s.selected)}` : ""}</small></summary><p>${esc(s.gate)}</p><small>上游依赖：${s.requires.map((id) => esc(ss.find((t) => t.id === id)?.name || id)).join("、") || "无"}</small>${nodeList(s, ui.works.filter((w) => groupOf(w) === p && graphOf(w).version === entry.graph.version).flatMap((w) => (w.calls || []).filter((c) => c.stage === s.id && c.version === s.version)), "template")}${attachedPreview(s.attachedNode)}</details>`,
        )
        .join("")}
    </div>
  </section>`;
}

function attachedPreview(a) {
  return a
    ? `<details class="skill" open><summary>${icon("stack")}<span>经验节点 · ${esc(a.title)}</span><small>v${a.version}</small></summary><p>${esc(a.text)}</p><div class="skill-file"><b>${icon("markdown")} ${esc(a.skill.filename || "SKILL.md")} · v${a.skill.version}</b><pre>${esc(a.skill.text)}</pre></div></details>`
    : "";
}

function showStage(w, key) {
  ui.node = key;
  render();
  $(".stage-inspector")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

async function saveStage(w) {
  const key = ui.node,
    d = w.draft.spec,
    routeEl = $("[name=stage-route]"),
    change = { version: w.version, digest: w.draft.digest };
  if (
    $("#stage-version") &&
    Number($("#stage-version").value) !== graphOf(w).stages.find((s) => s.id === key).version
  )
    change.stageVersions = { ...d.stageVersions, [key]: Number($("#stage-version").value) };
  if (routeEl) {
    if (routeEl.value === "invalid") throw Error("请重新选择模型。");
    const route = routeValue("stage-route");
    if (key in stages || key === "diagnose") {
      change.models = { ...d.models };
      if (
        $("#inherit")?.checked ||
        (!route && (!("defaultRoute" in change.models) || key === "diagnose"))
      )
        delete change.models[key];
      else change.models[key] = route;
    } else {
      change.advisors = { ...d.advisors };
      if (route) change.advisors[key] = route;
      else delete change.advisors[key];
    }
  }
  if ($("#skill-ref")) change.choices = { ...d.choices, [key]: $("#skill-ref").value };
  await command("contract/edit", change);
  ui.node = key;
  render();
}

function templateInfo(profile) {
  ui.templateProfile = profile;
  ui.templateVersion = null;
  ui.templateStage = null;
  ui.templateDraft = null;
  ui.tplMode = "browse";
  navigate("templates");
}

function insertNode(w) {
  const nodes = latestAssets().filter((n) => n.kind === "node" && n.profile === groupOf(w));
  modal(
    "绑定经验技能包",
    nodes.length
      ? `<p>草稿只绑定一个经验固化技能包。更换技能包会替换原绑定，不改变验收门槛。</p><label>选择技能包<select id="extra-node"><option value="">请选择</option>${nodes.map((n) => choiceOption(n.id, `${n.title} v${n.version}`)).join("")}</select></label><div id="placement" role="status"></div>`
      : "<p>该业务还没有已归档的经验固化技能包。独立复测通过并确认归档后，系统会自动沉淀。</p>",
    nodes.length ? btn("attach", "确认绑定到草稿", "check", "primary") : "",
  );
  if (!nodes.length) return;
  const input = $("#extra-node"),
    area = $("#placement"),
    confirm = $("[data-action=attach]");
  confirm.disabled = true;
  input.onchange = async () => {
    const nodeId = input.value;
    confirm.disabled = true;
    area.textContent = nodeId ? "正在核对合同…" : "";
    if (!nodeId) return;
    try {
      const placement = await api(`/works/${w.work_id}/suggest`, {
        nodeId,
        digest: w.draft.digest,
      });
      if (nodeId !== input.value || !input.isConnected) return;
      const name = (id) => graphOf(w).stages.find((s) => s.id === id).name;
      area.innerHTML = `<p>推荐绑定至：${esc(name(placement.stage))} Bot。${esc(placement.reason)}</p><label>目标 Bot<select id="node-stage">${placement.options.map((id) => choiceOption(id, name(id) + " Bot", placement.stage)).join("")}</select></label>${attachedPreview(nodes.find((n) => n.id === nodeId))}`;
      confirm.disabled = false;
    } catch (e) {
      if (nodeId === input.value) area.textContent = e.message;
    }
  };
}

function authSettingsView() {
  const config = ui.authConfig || {
    login_mode: "dingtalk",
    server_url: "https://fow.frame.infiscale.cn",
    ca_file: "",
  };
  return `<section class="source-panel auth-settings"><div><h2>\u56e2\u961f\u767b\u5f55</h2><p class="sub">\u9489\u9489\u767b\u5f55\u662f\u9ed8\u8ba4\u6a21\u5f0f\uff1b\u672c\u5730\u6a21\u5f0f\u4ec5\u7528\u4e8e\u79bb\u7ebf\u5b9e\u9a8c\u3002</p></div><div class="pair"><label><input type="radio" name="auth-login-mode" value="dingtalk" ${config.login_mode !== "local" ? "checked" : ""}>\u9489\u9489\u767b\u5f55\uff08\u9ed8\u8ba4\uff09</label><label><input type="radio" name="auth-login-mode" value="local" ${config.login_mode === "local" ? "checked" : ""}>\u672c\u5730\u6a21\u5f0f</label></div><label>\u56e2\u961f\u670d\u52a1\u5668\u5730\u5740<input id="auth-server-url" type="url" value="${esc(config.server_url || "")}" required></label><label>CA \u8bc1\u4e66\u8def\u5f84\uff08\u53ef\u9009\uff09<input id="auth-ca-file" value="${esc(config.ca_file || "")}"></label><div class="actions"><button type="button" class="primary" data-action="save-auth-config">\u4fdd\u5b58\u5e76\u91cd\u68c0</button><button type="button" class="plain" data-action="retry-team">\u91cd\u8bd5\u8fde\u63a5</button></div></section>`;
}

function appearanceSettingsView() {
  const dark = document.documentElement.dataset.theme === "dark";
  return `<section class="appearance-settings" aria-labelledby="appearance-settings-title">
    <div class="appearance-settings-head">
      <div>
        <h2 id="appearance-settings-title">外观设置</h2>
        <p class="sub">自由切换工作台浅色模式或深色模式，偏好会自动保存在本机并在重新打开后保持。</p>
      </div>
      <span class="meta-chip" data-theme-status>当前：${dark ? "深色模式" : "浅色模式"}</span>
    </div>
    <div class="appearance-theme-picker" role="group" aria-label="界面主题">
      <button
        type="button"
        class="appearance-theme-option${dark ? "" : " active"}"
        data-action="set-theme"
        data-theme-mode="light"
        aria-pressed="${String(!dark)}"
      >
        <span class="appearance-theme-icon">${icon("sun")}</span>
        <span class="appearance-theme-copy">
          <strong>浅色模式</strong>
          <small>明亮柔和的日间界面</small>
        </span>
        <span class="appearance-theme-check" aria-hidden="true">${icon("check")}</span>
      </button>
      <button
        type="button"
        class="appearance-theme-option${dark ? " active" : ""}"
        data-action="set-theme"
        data-theme-mode="dark"
        aria-pressed="${String(dark)}"
      >
        <span class="appearance-theme-icon">${icon("moon")}</span>
        <span class="appearance-theme-copy">
          <strong>深色模式</strong>
          <small>低眩光深色夜间界面</small>
        </span>
        <span class="appearance-theme-check" aria-hidden="true">${icon("check")}</span>
      </button>
    </div>
  </section>`;
}

function appUpdatePanel({ home = false } = {}) {
  const update = ui.update || {};
  if (update.available) {
    if (home && ui.updateDismissedVersion !== update.version) {
      return `<aside class="app-update-banner" role="status"><div><strong>Frame Our Work v${esc(update.version)} 已可用</strong><span>下载后会校验 SHA-256，再启动 Windows Setup。</span></div><div class="actions"><button type="button" class="primary" data-action="install-update">更新</button><button type="button" class="icon-button" data-action="dismiss-update" aria-label="关闭更新提示">×</button></div></aside>`;
    }
    return home
      ? ""
      : `<section class="source-panel app-update" role="status"><div><h2>应用更新</h2><p class="sub">发现新版本 v${esc(update.version)}，下载后会校验 SHA-256，再启动 Windows Setup。</p><small>${esc(update.assetName || "Windows Setup")} · ${Number(update.sizeBytes || 0).toLocaleString()} bytes · SHA-256 ${esc(update.sha256 || "未提供")}</small>${update.releaseNotes ? `<small>${esc(update.releaseNotes)}</small>` : ""}</div><div class="actions"><button type="button" class="primary" data-action="install-update">下载并安装</button></div></section>`;
  }
  if (update.error) {
    return `<section class="source-panel app-update" role="status"><div><h2>应用更新</h2><p class="sub">${esc(update.error)}</p></div>${home ? `<div class="actions"><button type="button" class="plain" data-view="settings">打开设置中的更新</button></div>` : ""}</section>`;
  }
  return update.configured === false
    ? `<section class="source-panel app-update" role="status"><div><h2>应用更新</h2><p class="sub">应用更新已禁用。</p></div>${home ? `<div class="actions"><button type="button" class="plain" data-view="settings">查看更新设置</button></div>` : ""}</section>`
    : "";
}

function modelView() {
  const ready = ui.providers.filter((p) => p.models.length),
    inactive = ui.providers.filter((p) => !p.models.length),
    source =
      ready.find((p) => p.id === ui.source) || ready.find((p) => p.agent === "codex") || ready[0];
  const i = ui.providers.indexOf(source),
    selected = source?.models.includes(ui.testModel) ? ui.testModel : source?.models[0];
  const probeEfforts = source ? effortValues(source, selected) : [];
  const updatePanel = appUpdatePanel();
  return `<section class="page connections">
    <div class="heading">
      <div>
        <h1>设置与模型连接</h1>
        <p class="sub">管理外观主题、团队登录与本机模型来源。模型与思考强度仅用于 Agent 驱动的 Bot。</p>
      </div>
      <div class="actions">
        <button type="button" class="primary" data-action="add-provider">${icon("plus")}添加自定义来源</button>
      </div>
    </div>
     ${appearanceSettingsView()}
     ${authSettingsView()}
     ${updatePanel}
     ${
      source
        ? `<div class="source-panel">
            <nav>
              <h3>可用来源 · ${ready.length}</h3>
              ${ready.map((p) => `<button data-source="${esc(p.id)}" aria-pressed="${source === p}"><i>${icon(p.agent ? "stack" : "monitor")}</i><span>${esc(p.label)}<small>${esc(p.wire)} · ${p.models.length} 个模型</small></span></button>`).join("")}
            </nav>
            <section>
              <div class="spread"><h2>${icon("bolt")} ${esc(source.label)}</h2><span class="meta-chip">${esc(source.wire)}</span>${source.id?.startsWith("api:") ? `<button class="plain" data-action="delete-provider" data-provider-id="${esc(source.id)}">删除来源</button>` : ""}</div>
              <div class="catalog">${source.models.map((m, j) => `<button data-test-model="${j}" data-provider="${i}" aria-pressed="${m === selected}">${icon(m === selected ? "check" : "circle")}${esc(m)}</button>`).join("")}</div>
              <div class="probe">
                <input type="hidden" name="probe" value="${i}">
                <input type="hidden" name="probe-model" value="${esc(selected)}">
                <label>思考强度<select name="probe-effort" ${probeEfforts.length ? "" : "disabled"}>${effortOptions(source, selected)}</select></label>
                <p>切换 Bot 时按合同交接目标、门槛、候选、结果和剩余预算，不读取模型的内部思考。</p>
                <div class="spread"><strong><code>${esc(selected)}</code></strong>${btn("probe-model", "测试连接", "bolt", "primary")}</div>
                <p id="test-result" role="status">将发送一次 JSON 请求，按来源计费。目录可见不代表已获调用权限。</p>
              </div>
            </section>
          </div>`
        : '<div class="await"><h2>未发现可用模型</h2><p>请检查本机 CC Switch / Codex CLI 配置，或点击右上角「添加自定义来源」。</p></div>'
    }
    ${inactive.length ? `<details class="expand"><summary>${icon("warn")} 未就绪的配置 · ${inactive.length}</summary>${inactive.map((p) => `<p>${esc(p.label)}　${esc(p.reason || "无模型目录")}</p>`).join("")}</details>` : ""}
  </section>`;
}

function openAddProviderModal() {
  modal(
    "添加自定义模型来源",
    `<form id="add-provider-form">
      <label>接口地址（HTTPS 或本机回环）<input name="base" type="url" placeholder="https://api.openai.com/v1" required></label>
      <div class="pair">
        <label>模型名称<input name="model" placeholder="gpt-5.4" maxlength="120" required></label>
        <label>协议<select name="wire">
          <option value="responses">OpenAI Responses（支持思考强度）</option>
          <option value="chat">OpenAI Chat Completions</option>
          <option value="anthropic">Anthropic Messages</option>
          <option value="gemini">Gemini generateContent</option>
        </select></label>
      </div>
      <label>API Key（仅保存在本机安全存储，不写入合同或团队服务端）<input name="apiKey" type="password" placeholder="sk-..." required></label>
      <label>支持的思考强度（逗号分隔，留空表示未声明）<input name="efforts" placeholder="low, medium, high"></label>
    </form>`,
    btn("close", "取消") + btn("submit-add-provider", "添加来源", "check", "primary"),
  );
}

function flexTrend(w, pairs) {
  const valid = pairs.filter(Boolean);
  if (!valid.length) return "";
  const ceiling =
    Math.max(...valid.flatMap((p) => [p.base.kernelMs, p.trial.kernelMs, p.trial.idealMs])) * 1.12;
  const plot = (fn, color, dash = "") =>
    `<path stroke="${color}" fill="none" stroke-width="2.2" stroke-dasharray="${dash}" d="${pairs.map((p, i) => (!p ? "" : `${pairs[i - 1] ? "L" : "M"}${x(i)} ${y(fn(p))}`)).join(" ")}"/>${pairs.map((p, i) => (p ? `<circle cx="${x(i)}" cy="${y(fn(p))}" r="4" fill="${color}"/>` : "")).join("")}`;
  const x = (i) => 55 + ((i + 0.5) * 740) / pairs.length,
    y = (n) => 157 - (n * 135) / ceiling;
  return `<div class="trend"><div class="spread"><h2>${icon("chart")} 逐轮 TPU 主核 · ms</h2><small>虚灰 基线 · <span class="accent">蓝色 候选</span> · <span class="good">绿色 硬件下界</span></small></div><svg viewBox="0 0 820 195" width="100%" role="img" aria-label="主核耗时和硬件下界">${[0, 0.5, 1].map((f) => `<text x="6" y="${y(ceiling * f) + 4}">${fmt(ceiling * f, 1)}</text><path d="M50 ${y(ceiling * f)}H810" stroke="var(--border-subtle)"/>`).join("")}${plot((p) => p.base.kernelMs, "var(--dim)", "5 4")}${plot((p) => p.trial.kernelMs, "var(--brand)")}<path stroke="var(--ctp-teal)" stroke-dasharray="5 4" d="M50 ${y(valid[0].trial.idealMs)}H810"/>${pairs.map((p, i) => `<text x="${x(i)}" y="181" text-anchor="middle">R${i + 1} · ${p ? fmt(p.trial.roofPct, 2) + "%" : "失败"}</text>`).join("")}</svg><small>横轴为每轮 Roofline 达成率。下界固定，失败轮次不连线。</small></div><div class="table-scroll"><table class="measurements"><thead><tr><th>轮次</th><th>尝试</th><th>Host</th><th>主核 / 基线</th><th>加速</th><th>达成率</th></tr></thead><tbody>${pairs.map((p, i) => `<tr><td>R${i + 1}</td><td>16 → ${w.candidates[i].payload.config.heads} 头</td>${p ? `<td>${ms(p.trial.hostMs)}</td><td>${ms(p.trial.kernelMs)} / ${ms(p.base.kernelMs)}</td><td class="${p.trial.speedup >= 1 ? "good" : ""}">${ratio(p.trial.speedup)}</td><td><b>${fmt(p.trial.roofPct, 2)}%</b></td>` : `<td colspan="4" class="bad">${esc(w.trials[i].failure_reason)}</td>`}</tr>`).join("")}</tbody></table></div>`;
}

function analysisPanel(w) {
  const model = w.contract.budget.models?.diagnose;
  if (!model) return "";
  const report = w.evidence.findLast((e) => ["regression_check", "regression"].includes(e.kind)),
    record = ev(w, "model_call").findLast((c) => c.sourceDigest === report?.digest);
  return `<div class="asset-links"><div><h2>${icon("diagnose")} 报告分析 · ${esc(model.model)}</h2><small>${record ? `${duration(record.elapsedMs)} · 输入 ${count(record.usage?.input)} / 输出 ${count(record.usage?.output)} Token` : "仅发送回归摘要，不改变验收结论。"}</small></div><button data-llo="diagnose">${icon("bolt")}${record ? "重新分析" : "请求分析"}</button></div>${record?.output ? `<pre>${esc(record.output)}</pre>` : ""}`;
}

function regressionView(w) {
  const r = lastCheck(w),
    actions = {
      contract_frozen: ["run", "执行回归", "play"],
      verifying: ["verify", "独立复跑", "refresh"],
      waiting_approval: ["archive", "确认归档", "check"],
    },
    go = actions[w.status];
  const tabs = [
    ["trace", "Bot 拓扑与回归", "fork"],
    ["report", "复测报告", "shield"],
    ["artifacts", `产物与记录${ensureRunLiveState(w.work_id).artifacts ? ` · ${ensureRunLiveState(w.work_id).artifacts.length}` : ""}`, "artifact"],
    ["spec", "任务合同", "json"],
    ["events", "原始记录", "clock"],
  ];
  return `<section class="page">
    <div class="heading">
      <div>
        <div class="title"><h1>${esc(w.title)}</h1>${label(w)}</div>
        <p class="objective">${esc(w.objective)}</p>
      </div>
      <div class="actions">${go ? `<button class="primary" data-llo="${go[0]}">${icon(go[2])}${go[1]}</button>` : ""}</div>
    </div>
    ${renderHumanGateBar(w)}
    ${renderRunContext(w)}
    <nav class="tabs" role="tablist" aria-label="回归任务视图">${tabs
      .map(
        ([k, t, ic]) =>
          `<button role="tab" aria-selected="${k === ui.tab}" class="${k === ui.tab ? "active" : ""}" data-tab="${k}">${icon(ic)}${t}</button>`,
      )
      .join("")}</nav>
    ${
      ui.tab === "events"
        ? events(w, [])
        : ui.tab === "artifacts"
          ? renderRoundtablePanel(w) + renderArtifactsBrowser(w)
          : ui.tab === "spec"
            ? `<section class="document"><div class="spread"><h2>${icon("json")} 任务合同</h2><code>${esc(w.contract_digest)}</code></div><pre style="margin-top:12px">${json(w.contract)}</pre></section>`
            : ui.tab === "report"
              ? `<section class="document"><h2>${icon("shield")} 复测报告 · <code>${w.contract.base_revision.slice(0, 8)}</code></h2><p>${r ? `通过用例 ${r.success} / ${r.total}；${r.sameCases == null ? "首次回归" : r.sameCases ? "复跑清单一致" : "复跑清单有变"}。` : "尚未生成复测报告。"}</p>${r ? r.cases.map((c) => `<p class="${c.state === "pass" ? "" : "bad"}"><code>${esc(c.state)}　${esc(c.name)}</code> ${esc(c.reason)}</p>`).join("") : '<div class="await"><h2>等待执行离线回归</h2><p>执行回归后，报告会在这里显示每个用例的结果与阻塞原因。</p></div>'}</section>`
            : graph(w) +
              renderRoundtablePanel(w) +
              `<div class="table-title"><h2>${icon("shield")} 回归报告 · <code>${w.contract.base_revision.slice(0, 8)}</code></h2><small>${w.contract.workload.tests.length} 个测试模块</small></div>${
                r
                  ? stats([
                      ["通过用例", `${r.success} / ${r.total}`, "本次执行", "check"],
                      [
                        "失败或错误",
                        String(r.cases.filter((c) => ["error", "failure"].includes(c.state)).length),
                        "断言或环境错误",
                        "error",
                      ],
                      [
                        "跳过",
                        String(r.cases.filter((c) => c.state === "skipped").length),
                        "跳过即不通过",
                        "warn",
                      ],
                      [
                        "耗时与一致性",
                        duration(r.elapsedMs),
                        r.sameCases == null
                          ? "首次回归"
                          : r.sameCases
                            ? "复跑清单一致"
                            : "复跑清单有变",
                        "clock",
                      ],
                    ]) +
                    `${r.missingModules?.length ? `<p class="warning">缺少用例：${esc(r.missingModules.join(", "))}</p>` : ""}${r.matchesNode === false ? '<p class="warning">用例清单与绑定技能包不一致。</p>' : ""}${analysisPanel(w)}${assetLinks(w)}${w.contract.workload.tests
                      .map((path) => {
                        const cases = r.cases.filter((c) =>
                          c.name.includes(path.split("/").pop().slice(0, -3)),
                        );
                        const okCount = cases.filter((c) => c.state === "pass").length;
                        const allOk = cases.length > 0 && okCount === cases.length;
                        return `<details class="expand"><summary>${icon(allOk ? "check" : "error")} <code>${esc(path)}</code>　<span class="${allOk ? "good" : "bad"}">${okCount} / ${cases.length}</span></summary>${cases.map((c) => `<p class="${c.state === "pass" ? "" : "bad"}"><code>${esc(c.state)}　${esc(c.name)}</code> ${esc(c.reason)}</p>`).join("")}</details>`;
                      })
                      .join("")}`
                  : '<div class="await"><h2>等待执行离线回归</h2><p>在临时目录检查固定提交，未提交的修改不参与。所有用例通过后，另起目录复跑。</p></div>'
              }` +
              renderArtifactsBrowser(w, true)
    }
  </section>`;
}

function assetLinks(w) {
  if (!["waiting_approval", "archived", "exported", "no_winner"].includes(w.status)) return "";
  const assets = latestAssets().filter((a) => a.workId === w.work_id),
    final = (isLlo(w) || isFlex(w)) && ["archived", "exported"].includes(w.status);
  return `<section class="asset-links"><div><h2>${icon("stack")} 经验库${assets.some((a) => a.source === "automatic") ? " · 已自动沉淀" : ""}</h2><small>${assets.length ? assets.map((a) => esc(a.title) + " v" + a.version).join(" · ") : final ? "旧任务可手动补充经验。" : "未确认结果只保留为观察。"}</small></div><div class="actions"><details><summary>手动补充</summary><button data-extract="memory">${icon("memory")}记录经验</button>${final ? `<button data-extract="skill">${icon("markdown")}提炼技能</button>` : ""}${final && assets.some((a) => a.kind === "skill") ? `<button data-extract="node">${icon("bot")}固化技能包</button>` : ""}</details><button data-view="library">${icon("stack")}查看经验库</button></div></section>`;
}

function library() {
  const kind = ui.kind || "memory",
    items = latestAssets().filter((a) => a.kind === kind),
    modules = [...new Set(items.map((a) => a.module))];
  const works = ui.works.filter(
    (w) => !w.teamRecord && ["archived", "exported", "waiting_approval", "no_winner"].includes(w.status),
  );
  return `<section class="page">
    <div class="heading">
      <div><h1>经验库</h1><p class="sub">${{ memory: "验证完成后自动沉淀观察与反例，供 Bot 记忆引用。未确认的结果不会生成可复用技能。", skill: "归档通过后自动生成 Markdown 技能（SKILL.md），修订时保留历史版本。", node: "由验收归档沉淀的固化经验技能包，可绑定到指定 Bot 复验（仍须重测，不继承通过状态）；团队级 Bot 定义请前往「Bot」库管理。" }[kind]}</p></div>
      <div class="actions">
        <button type="button" data-view="bots">${icon("bot")}前往 Bot 库</button>
        <span class="meta-chip">${icon("stack")} 本地工作区 · ${latestAssets().length} 项有效资产</span>
      </div>
    </div>
    <nav class="tabs" role="tablist" aria-label="经验资产分类">${Object.entries(kindNames)
      .map(
        ([k, t]) =>
          `<button role="tab" aria-selected="${k === kind}" data-kind="${k}" class="${k === kind ? "active" : ""}">${icon(kindIcons[k])}${t}</button>`,
      )
      .join("")}</nav>
    ${teamAssets(kind)}
    ${
      modules
        .map(
          (m) =>
            `<h2 class="module">${icon("layers")} ${esc(m)}</h2>${items
              .filter((a) => a.module === m)
              .map(
                (a) =>
                  `<article class="entry"><div><h2>${icon(kindIcons[a.kind])}${esc(a.title)} <span class="meta-chip">v${a.version}</span><small>${esc(a.profile)}</small></h2><p>${a.source === "automatic" ? "自动沉淀" : "手动维护"} · ${a.verified ? "来源已确认" : "仅观察"} · <code>${esc(a.revision.slice(0, 9))}</code></p><details><summary>${icon(a.kind === "skill" ? "markdown" : "file")} ${esc(a.kind === "skill" ? a.filename || "SKILL.md" : "内容与适用范围")}</summary><pre>${esc(a.text)}</pre><small>范围 ${esc(a.scope.slice(0, 12))} · 新任务重新验证</small></details>${a.skill ? attachedPreview(a) : ""}<p>${a.skill ? `绑定 ${esc(a.skill.title)} v${a.skill.version} · ` : ""}<button class="link" data-report="${a.workId}">来源与证据</button> · <code>${esc(a.proof?.slice(0, 12) || "无复测")}</code></p><details><summary>${icon("clock")} 版本记录</summary>${ui.assets
                    .filter((x) => x.id === a.id)
                    .map((x) => `<p>v${x.version} · ${date(x.createdAt)}　${esc(x.text)}</p>`)
                    .join("")}</details></div><div class="actions">${a.kind === "node" && [LLO, FLEX, ADAPT].includes(a.profile) ? `<button data-use="${a.id}" class="primary">${icon("plus")}用于新任务</button>` : ""}${ui.team && ui.team.principal.role !== "reader" ? `<button data-share="${a.id}">${icon("share")}分享至团队</button>` : ""}<button data-edit="${a.id}">${icon("edit")}修订</button><button data-download="${a.id}">${icon("download")}导出</button><button data-retire="${a.id}">${icon("retire")}停用</button></div></article>`,
              )
              .join("")}`,
        )
        .join("") || '<div class="await"><h2>这个分类还没有内容</h2><p>业务任务完成复测并确认归档后会自动沉淀到这里。</p></div>'
    }
    <h2 class="module">${icon("archive")} 来源任务</h2>
    ${works.map((w) => `<article class="entry"><div>${link(w.work_id, w.title)}　${label(w)}</div><button data-report="${w.work_id}">${icon("file")}打开报告</button></article>`).join("") || '<p class="empty">完成验收后，任务会出现在这里。</p>'}
  </section>`;
}

function extract(w, kind, a) {
  const c = specOf(w),
    skills = latestAssets().filter((s) => s.kind === "skill" && s.workId === w.work_id),
    r = lastCheck(w);
  const description = r
    ? `${r.success}/${r.total} 个用例通过 · ${c.workload.suite}`
    : w.verification
      ? `复测 ${ms(w.verification.receipt.metrics.latencyMs)}，配置 ${JSON.stringify(w.candidates.find((x) => x.candidate_id === w.verification.candidateId)?.payload.config)}`
      : "本轮未达到合同目标。";
  modal(
    kindNames[kind],
    `<p>${esc(description)}</p><label>所属模块<input id="module" maxlength="60" value="${esc(a?.module || (r ? "LLOScope / 解析" : "Kernel / Attention"))}"></label><label>名称<input id="asset-title" maxlength="100" value="${esc(a?.title || w.title)}"></label>${kind === "skill" ? '<label>从本机导入 Markdown<input id="import-skill" type="file" accept=".md,text/markdown"></label>' : ""}<label>适用条件与做法<textarea id="insight" rows="4" maxlength="2000">${esc(a?.text || (kind === "memory" ? description : ""))}</textarea></label>${kind === "node" ? `<label>绑定技能<select id="skill">${skills.map((s) => `<option value="${s.id}" ${s.id === a?.skill?.id ? "selected" : ""}>${esc(s.title)} v${s.version}</option>`).join("")}</select></label><p>${r ? "再执行时强制比对完整用例清单。" : "保留原验收规则，Flex 首轮强制复验此分组。"}</p>` : ""}`,
    `<button class="primary" data-publish="${kind}" data-work="${w.work_id}" data-asset="${a?.id || ""}">${icon("check")}保存版本</button>`,
  );
  if ($("#import-skill"))
    $("#import-skill").onchange = (e) =>
      action(async () => {
        const file = e.target.files[0],
          target = $("#insight");
        if (!file) return;
        if (!/\.md$/i.test(file.name) || file.size > 8000)
          throw Error("请选择不超过 8 KB 的 UTF-8 Markdown。");
        const text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
        if (!text.trim() || text.length > 2000) throw Error("技能正文应为 1 至 2000 字符。");
        target.value = text;
        target.focus();
      });
}

async function saveTemplateDirect() {
  const draft = ui.templateDraft;
  if (!draft) return;
  const payload = {
    profile: draft.profile,
    derivedFrom: draft.baseVersion,
    stageVersions: draft.stageVersions,
  };
  if (draft.label?.trim()) payload.label = draft.label.trim();
  if (draft.note?.trim()) payload.note = draft.note.trim();
  if (draft.profile === FLEX) {
    if (Object.keys(draft.choices || {}).length) payload.choices = draft.choices;
    const sp = Number(draft.speedup);
    if (!Number.isFinite(sp) || sp <= 1) throw Error("基线提升倍数必须大于 1。");
    payload.targetRatio = 1 / sp;
    payload.minRooflinePct = Number(draft.minRooflinePct);
    payload.maxTrials = Math.round(Number(draft.maxTrials));
  } else {
    payload.suite = draft.suite;
  }
  if (draft.nodeId) {
    payload.nodeId = draft.nodeId;
    payload.nodeStage = draft.nodeStage;
  }
  const entry = await api("/templates", payload);
  ui.templates = await api("/templates");
  ui.templateProfile = entry.profile;
  ui.templateVersion = entry.graph.version;
  ui.templateDraft = null;
  render();
  $("#notice").textContent = `已保存模板 v${entry.graph.version}`;
}

function structuredError(message, field) {
  const alert = $("#struct-error");
  alert.hidden = !message;
  alert.textContent = message;
  if (message) {
    field?.setAttribute("aria-invalid", "true");
    (field || alert).focus({ preventScroll: true });
    alert.scrollIntoView({ block: "nearest" });
  }
}

function highlightStructured() {
  const state = ui.structuredTpl;
  const selected = state.bots.find((row) => row.id === state.selectedId);
  const upstream = selected?.dependsOn || [];
  const downstream = selected ? state.bots.filter((row) => row.dependsOn.includes(selected.id)).map((row) => row.id) : [];
  const index = state.bots.indexOf(selected);
  document.querySelectorAll("[data-struct-node], [data-struct-row]").forEach((el) => {
    const i = Number(el.dataset.structNode ?? el.dataset.structRow);
    el.classList.toggle("is-selected", i === index);
    el.classList.toggle("is-upstream", upstream.includes(state.bots[i].id));
    el.classList.toggle("is-downstream", downstream.includes(state.bots[i].id));
    if (el.matches("button")) el.setAttribute("aria-pressed", String(i === index));
  });
  document.querySelectorAll("[data-structured] path[data-from]").forEach((edge) => {
    edge.classList.toggle("is-upstream", Number(edge.dataset.to) === index);
    edge.classList.toggle("is-downstream", Number(edge.dataset.from) === index);
  });
  $("#struct-feedback").textContent = selected
    ? `当前：${selected.id}　上游：${upstream.join("、") || "无"}　下游：${downstream.join("、") || "无"}`
    : "点击 Bot 定位编辑行 · Ctrl + 滚轮缩放 · 拖动空白处平移";
}

function structuredProblem(rows) {
  if (!rows.length) return "请至少添加一个 Bot。";
  const ids = new Map();
  for (const [i, row] of rows.entries()) {
    const id = row.id.trim();
    if (row.editId != null) return `第 ${i + 1} 行的实例 ID ${row.editId ? "重复，请重新填写" : "不能为空"}。`;
    if (!id) return `第 ${i + 1} 行的实例 ID 不能为空。`;
    if (ids.has(id)) return `实例 ID「${id}」重复，请为每个实例填写不同的 ID。`;
    if (!Object.hasOwn(GATE_MODE_LABELS, row.gateMode)) return `请为「${id}」选择有效门禁。`;
    ids.set(id, i);
  }
  const edges = [];
  for (const [i, row] of rows.entries()) {
    for (const dep of row.dependsOn) {
      if (dep === row.id) return `「${dep}」不能依赖自身。`;
      if (!ids.has(dep)) return `「${row.id}」的上游「${dep}」不存在，请检查实例 ID。`;
      edges.push([ids.get(dep), i]);
    }
  }
  if (computeTopologicalDagLayout(rows, edges).hasCycle) return "这条依赖会形成循环，请选择其他上游。";
  return "";
}

function refreshStructuredPreview() {
  const box = $("[data-structured]");
  if (!box) return;
  const next = document.createElement("template");
  next.innerHTML = renderMiniAutoDagPreview(ui.structuredTpl.bots, "实时自动布局 DAG 预览", true);
  // Leave the table, its focus, and the active canvas listeners in place.
  box.querySelector(".map").replaceWith(next.content.querySelector(".map"));
  box.querySelector(".spread small").replaceWith(next.content.querySelector(".spread small"));
  dagCanvas.refresh();
  highlightStructured();
}

async function workspaceAction(el, w) {
  const d = el.dataset,
    a = latestAssets().find((x) => x.id === (d.edit || d.download || d.use || d.retire || d.asset));
  if (d.action === "inspect-local-repo") {
    const form = $("#create");
    if (form?.inspectLocalRepo) await form.inspectLocalRepo();
  } else if (d.action === "proton-create" || d.protonFile) return protonAction(d, w);
  if (d.action === "save-manifest")
    downloadJson(JSON.parse($("#snapshot").value), `${w.work_id}.json`);
  else if (d.action === "toggle-attention") {
    ui.attentionOnly = !ui.attentionOnly;
    if (!ui.attentionOnly) ui.opsFilter = "all";
    render();
  } else if (d.action === "new-bot") {
    openCreateBotModal();
  } else if (d.action === "submit-new-bot") {
    await submitCreateBot();
  } else if (d.action === "refresh-bots") {
    await loadBotsData();
    render();
  } else if (d.botDomain) {
    ui.botDomain = d.botDomain;
    render();
  } else if (d.botMode) {
    ui.botMode = d.botMode;
    render();
  } else if (d.botSelect) {
    ui.selectedBotId = d.botSelect;
    render();
  } else if (d.botToTemplate) {
    const item = (ui.bots || []).find((b) => b.bot_id === d.botToTemplate);
    if (item) {
      const { view: bot } = getActiveBotView(item);
      const state = (ui.structuredTpl ??= structuredStateFromEntry({ domain: bot.domain }));
      state.addIndex = ui.bots.indexOf(item);
      const baseId = bot.stage_id || bot.bot_id.replace(/[^a-zA-Z0-9_]/g, "_");
      let instId = baseId;
      let idx = 2;
      while (state.bots.some((x) => x.id === instId)) instId = `${baseId}_${idx++}`;
      const lastId = state.bots.at(-1)?.id;
      state.bots.push({
        id: instId,
        botId: bot.bot_id,
        version: bot.version,
        name: bot.name,
        execution_mode: bot.execution_mode,
        dependsOn: lastId ? [lastId] : [],
        gateMode: bot.acceptance_gate?.mode || "none",
      });
    }
    ui.tplMode = "structured";
    navigate("templates");
  } else if (d.botInviteRun) {
    openInviteBotToRunModal(d.botInviteRun);
  } else if (d.action === "confirm-bot-invite") {
    const targetId = $("#invite-target-run")?.value;
    const reasonText = $("#invite-reason")?.value || "";
    if (!targetId) throw Error("请选择目标任务。");
    await submitInviteRoundtable(targetId, d.botId, reasonText);
  } else if (d.action === "invite-roundtable" && w) {
    if (!ui.bots?.length) await loadBotsData().catch(() => {});
    openInviteRoundtableModal(w);
  } else if (d.action === "confirm-rt-invite" && w) {
    const botId = $("#rt-invite-bot")?.value;
    const reasonText = $("#rt-invite-reason")?.value || "";
    if (!botId) throw Error("请选择要邀请的 Bot。");
    await submitInviteRoundtable(w.work_id, botId, reasonText);
  } else if (d.action === "poll-events" && w) {
    await Promise.all([fetchRunEvents(w.work_id, false), fetchRunArtifacts(w.work_id, true)]);
    render();
  } else if (d.evFilter) {
    ui.runEventFilter = d.evFilter;
    render();
  } else if (d.gateApprove && w) {
    await submitGateDecision(w, d.gateApprove, d.gateAttempt || 1, "approve", "");
  } else if (d.gateReject && w) {
    openGateRejectModal(w, d.gateReject, d.gateAttempt || 1);
  } else if (d.action === "confirm-gate-reject" && w) {
    const comment = ($("#gate-reject-comment")?.value || "").trim();
    if (!comment) throw Error("驳回门禁时必须填写驳回原因。");
    await submitGateDecision(w, d.gateId, d.gateAttempt || 1, "reject", comment);
  } else if (d.action === "refresh-artifacts") {
    const wid = d.workId || w?.work_id;
    if (wid) {
      await fetchRunArtifacts(wid, true);
      render();
    }
  } else if (d.artifactPick) {
    const wid = d.workId || w?.work_id;
    if (wid) {
      const live = ensureRunLiveState(wid);
      live.selectedArtifactId = d.artifactPick;
      live.artifactDetail = await api(`/runs/${wid}/artifacts/${encodeURIComponent(d.artifactPick)}`);
      render();
    }
  } else if (d.artifactDownload) {
    const wid = d.workId || w?.work_id;
    const live = ensureRunLiveState(wid);
    let detailObj = live.artifactDetail;
    if (!detailObj || detailObj.artifact?.artifact_id !== d.artifactDownload) {
      detailObj = await api(`/runs/${wid}/artifacts/${encodeURIComponent(d.artifactDownload)}`);
    }
    const blob = new Blob([detailObj.content || ""], { type: detailObj.contentType || "text/plain" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = detailObj.artifact?.name || `${d.artifactDownload}.txt`;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
  } else if (d.tplMode) {
    if (d.editStructured) {
      const entry = ui.templates.catalog.find((e) => e.structured &&
        e.profile === ui.templateProfile && e.graph.version === Number(d.editStructured));
      if (!entry) throw Error("未找到该模板版本，请刷新后重试。");
      ui.structuredTpl = structuredStateFromEntry(entry);
    } else if (d.newStructured) {
      ui.structuredTpl = structuredStateFromEntry({ domain: d.newStructured });
    }
    ui.tplMode = d.tplMode;
    if (!ui.bots?.length) await loadBotsData().catch(() => {});
    render();
  } else if (d.action === "generate-tpl-draft") {
    const promptText = ($("#tpl-prompt-input")?.value || "").trim();
    const allowedSel = $("#tpl-prompt-allowed");
    const allowedBotIds = allowedSel ? [...allowedSel.selectedOptions].map((o) => o.value) : [];
    const res = await api("/templates/draft", { prompt: promptText, allowedBotIds });
    ui.promptTpl = {
      prompt: promptText,
      allowedBotIds,
      draft: res.draft,
      warnings: res.warnings || [],
    };
    render();
  } else if (d.action === "promote-draft-to-structured") {
    const dr = ui.promptTpl?.draft;
    if (dr) {
      ui.structuredTpl = {
        name: ($("#prompt-draft-name")?.value || dr.name || "").trim(),
        domain: dr.domain || "通用",
        note: dr.description || "",
        bots: dr.bots.map((b) => ({ ...b, dependsOn: [...(b.dependsOn || [])] })),
      };
      ui.tplMode = "structured";
      render();
    }
  } else if (d.action === "save-prompt-draft") {
    const dr = ui.promptTpl?.draft;
    if (!dr) return;
    const tplName = ($("#prompt-draft-name")?.value || dr.name || "").trim();
    const saved = await api("/templates", {
      name: tplName,
      domain: dr.domain,
      note: dr.description,
      bots: dr.bots.map(({ id, botId, version, dependsOn, gateMode }) => ({
        id,
        botId,
        version,
        dependsOn,
        gateMode,
      })),
    });
    ui.templates = await api("/templates");
    ui.templateProfile = saved.profile;
    ui.templateVersion = saved.graph.version;
    ui.tplMode = "browse";
    render();
    $("#notice").textContent = `已保存模板：${saved.label || saved.graph.name}`;
  } else if (d.action === "struct-add-row") {
    const bot = (ui.bots || [])[$("#struct-add-bot").selectedIndex];
    if (!bot) return structuredError("请先选择一个可用的 Bot。");
    const state = ensureStructuredBuilderState();
    const baseId = bot.stage_id || bot.bot_id.replace(/[^a-zA-Z0-9_]/g, "_");
    let instId = baseId;
    let idx = 2;
    while (state.bots.some((x) => x.id === instId)) instId = `${baseId}_${idx++}`;
    const prevId = state.bots.at(-1)?.id;
    state.bots.push({
      id: instId,
      botId: bot.bot_id,
      version: bot.version,
      name: bot.name,
      execution_mode: bot.execution_mode,
      dependsOn: prevId ? [prevId] : [],
      gateMode: bot.acceptance_gate?.mode || "none",
    });
    state.selectedId = instId;
    state.addIndex = $("#struct-add-bot").selectedIndex;
    render();
  } else if (d.structRemove != null) {
    const state = ensureStructuredBuilderState();
    const idx = Number(d.structRemove);
    const removed = state.bots.splice(idx, 1)[0];
    if (removed) {
      if (state.selectedId === removed.id) state.selectedId = null;
      for (const row of state.bots) {
        row.dependsOn = row.dependsOn.filter((dep) => dep !== removed.id);
      }
    }
    render();
  } else if (d.action === "save-structured-tpl") {
    const state = ensureStructuredBuilderState();
    const name = ($("#struct-tpl-name")?.value || state.name || "").trim();
    const domain = $("#struct-tpl-domain")?.value || state.domain || "通用";
    const note = ($("#struct-tpl-note")?.value || state.note || "").trim();
    if (!name) return structuredError("请填写模板名称。", $("#struct-tpl-name"));
    const problem = structuredProblem(state.bots);
    if (problem) return structuredError(problem, $(".struct-id-input[aria-invalid=true]"));
    $("#struct-tpl-name").removeAttribute("aria-invalid");
    structuredError("");
    state.name = name;
    state.domain = domain;
    state.note = note;
    const saved = await api("/templates", {
      name,
      domain,
      note,
      bots: state.bots.map(({ id, botId, version, dependsOn, gateMode }) => ({
        id,
        botId,
        version,
        dependsOn,
        gateMode,
      })),
    });
    ui.templates = await api("/templates");
    ui.templateProfile = saved.profile;
    ui.templateVersion = saved.graph.version;
    ui.tplMode = "browse";
    render();
    $("#notice").textContent = `已保存结构化模板：${saved.label || saved.graph.name}`;
  } else if (d.action === "add-provider") {
    openAddProviderModal();
  } else if (d.action === "submit-add-provider") {
    const form = $("#add-provider-form");
    if (!form) return;
    const f = new FormData(form);
    const effortsRaw = String(f.get("efforts") || "").trim();
    const efforts = effortsRaw
      ? effortsRaw
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean)
      : [];
    const res = await api("/providers", {
      base: String(f.get("base") || "").trim(),
      model: String(f.get("model") || "").trim(),
      wire: String(f.get("wire") || "responses"),
      apiKey: String(f.get("apiKey") || "").trim(),
      efforts,
    });
    ui.providers = res.providers || [];
    ui.source = res.id;
    dialog.close();
    render();
    $("#notice").textContent = "已添加自定义模型来源。";
  } else if (d.action === "delete-provider") {
    const id = el.dataset.providerId;
    if (!id || !window.confirm("删除这个本机模型来源？")) return;
    const res = await api("/providers", { action: "delete", id });
    ui.providers = res.providers || [];
    ui.source = ui.providers.find((p) => p.models?.length)?.id || null;
    render();
    $("#notice").textContent = "已删除本机模型来源。";
  } else if (d.monitorGroup != null) {
    ui.monitorGroup = d.monitorGroup;
    render();
  } else if (d.monitorPanel) {
    const leavingSky = skyPanelActive();
    ui.monitorPanel = d.monitorPanel;
    if (skyPanelActive()) await loadSkyDashboard();
    else {
      clearSkyDashboard();
      render();
      if (leavingSky) {
        await loadMonitorData();
        if (ui.view === "monitor" && ui.monitorPanel === "kernels") render();
      }
    }
  } else if (d.monitorRun != null) {
    ui.monitorRunId = d.monitorRun;
    await fetchRunArtifacts(d.monitorRun, true).catch(() => {});
    render();
  } else if (d.action === "check-sky-dashboard" || d.action === "open-sky-here") {
    await loadSkyDashboard(d.action === "open-sky-here" ? "_self" : "_blank");
  } else if (d.action === "refresh-monitor") {
    if (skyPanelActive()) await loadSkyDashboard();
    else {
      await loadMonitorData();
      render();
    }
  } else if (d.action === "close-inspector") {
    ui.node = false;
    render();
  } else if (d.action === "reset-tpl-draft") {
    ui.templateDraft = null;
    render();
  } else if (d.action === "save-tpl-direct") {
    await saveTemplateDirect();
  } else if (d.opsFilter) {
    ui.opsFilter = d.opsFilter;
    render();
  } else if (d.tplStage) {
    ui.templateStage = d.tplStage;
    render();
  } else if (d.templateVersion) {
    ui.templateVersion = Number(d.templateVersion);
    ui.templateDraft = null;
    render();
  } else if (d.templateEdit) navigate("detail", d.templateEdit);
  else if (d.node) showStage(w, d.node);
  else if (d.zoom != null) dagCanvas?.zoom(Number(d.zoom));
  else if (d.action === "apply-stage") await saveStage(w);
  else if (d.action === "stage-review")
    await command("review", { version: w.version, stage: ui.node });
  else if (d.action === "json-contract") modal("合同预览", `<pre>${json(specOf(w))}</pre>`);
  else if (d.action === "result")
    downloadJson(await api(`/works/${w.work_id}/result`), `${w.work_id}-result.json`);
  else if (d.action === "lower") {
    el.textContent = "正在筛选…";
    const h = ev(w, "dispatch").at(-1)?.request?.heads?.candidate;
    await command("lower", {
      version: w.version,
      heads: [...new Set([h, 12, 8, 4, 6, 3, 2, 1])].slice(0, w.max_trials),
    });
  } else if (d.action === "insert-node") insertNode(w);
  else if (d.action === "attach")
    await command("contract/edit", {
      version: w.version,
      digest: w.draft.digest,
      nodeId: $("#extra-node").value,
      nodeStage: $("#node-stage").value,
    });
  else if (d.action === "handoff")
    modal(
      "Bot 交接 · 本地完整状态",
      `<p>模型请求按用途裁剪，验收只读取执行证据。</p><pre>${json(await api(`/works/${w.work_id}/handoff/${ui.node}`))}</pre>`,
    );
  else if (d.action === "save-template") {
    const entry = await api(`/works/${w.work_id}/save-template`, {
      version: w.version,
      digest: w.draft.digest,
    });
    ui.templates = await api("/templates");
    ui.templateProfile = entry.profile;
    ui.templateVersion = entry.graph.version;
    ui.templateDraft = null;
    ui.tplMode = "browse";
    navigate("templates");
  } else if (d.template) templateInfo(d.template);
  else if (d.run) {
    dialog.close();
    ui.nextTemplate = ui.templates.catalog.find(
      (e) => e.profile === d.run && e.preset && e.graph.version === Number(d.version),
    );
    ui.nextProfile = d.run;
    ui.providers = (await api("/models")).providers;
    navigate("new");
  } else if (d.owner) {
    ui.mine = d.owner === "mine";
    render();
  } else if (d.fold) {
    ui.fold ??= {};
    ui.fold[d.fold] = !ui.fold[d.fold];
    render();
  } else if (d.action === "fold-all") {
    ui.fold = Object.fromEntries([LOCAL_RUN, FLEX, LLO, ADAPT, PROTON, "local"].map((k) => [k, !ui.fold?.[FLEX]]));
    render();
  } else if (d.source) {
    ui.source = d.source;
    ui.testModel = null;
    render();
  } else if (d.testModel != null) {
    ui.testModel = ui.providers[d.provider].models[Number(d.testModel)];
    render();
  } else if (d.llo) {
    el.textContent = "正在处理…";
    await command(d.llo, { version: w.version, confirmed: d.llo === "archive" });
  } else if (d.action === "edit-draft") {
    ui.editing = w.work_id;
    ui.view = "new";
    render();
  } else if (d.action === "cancel" && ui.editing) navigate("detail", ui.editing);
  else if (d.kind) {
    ui.kind = d.kind;
    render();
  } else if (d.report) {
    navigate("detail", d.report);
    ui.tab = isLlo(current()) ? "trace" : "report";
    render();
  } else if (d.extract) extract(w, d.extract);
  else if (d.edit) extract(byId(a.workId), a.kind, a);
  else if (d.use) {
    ui.nextNode = a.id;
    ui.nextProfile = a.profile;
    navigate("new");
  } else if (d.download) {
    downloadJson(a, `fow-${a.kind}-${a.id}-v${a.version}.json`);
  } else if (d.retire)
    modal(
      "停用资产",
      `<p>停用 ${esc(a.title)} 的全部版本。${a.kind === "skill" ? "依赖此技能的固化技能包也会停用。" : ""}已冻结的合同保留原始快照。</p>`,
      `<button data-disable="yes" data-asset="${a.id}">${icon("retire")}确认停用</button>`,
    );
  else if (d.publish || d.disable) {
    const data = a ? { id: a.id, version: a.version } : {};
    if (d.disable) data.retire = true;
    else
      Object.assign(data, {
        kind: d.publish,
        workId: d.work,
        module: $("#module").value,
        title: $("#asset-title").value,
        text: $("#insight").value,
        skillId: $("#skill")?.value,
      });
    ui.assets = (await api("/library", data)).assets;
    dialog.close();
    if (d.publish) ui.kind = d.publish;
    render();
  } else return false;
  return true;
}

document.addEventListener("change", (e) => {
  if (e.target.name === "login-login-mode") {
    syncLoginModeFields();
    return;
  }
  // Structured template builder editors
  const state = ui.structuredTpl;
  if (e.target.id === "struct-add-bot" && state) state.addIndex = e.target.selectedIndex;
  if (e.target.dataset.structDep != null && state) {
    const idx = Number(e.target.dataset.structDep);
    const dep = e.target.value;
    const row = state.bots[idx];
    const deps = row.dependsOn.filter((id) => id !== dep);
    if (e.target.checked) deps.push(dep);
    const candidate = state.bots.map((item, i) => i === idx ? { ...item, dependsOn: deps } : item);
    const problem = structuredProblem(candidate);
    if (problem && e.target.checked) {
      e.target.checked = false;
      return structuredError(`${row.id} ← ${dep}：${problem}`);
    }
    row.dependsOn = deps;
    state.selectedId = row.id;
    structuredError("");
    refreshStructuredPreview();
    return;
  }
  if (e.target.dataset.structIdx != null && state) {
    const idx = Number(e.target.dataset.structIdx);
    const row = state.bots[idx];
    const value = e.target.value.trim();
    if (e.target.dataset.structField === "id") {
      const oldId = row.id;
      if (!value || state.bots.some((other) => other !== row && other.id === value)) {
        row.editId = value;
        return structuredError(value ? `实例 ID「${value}」重复，请换一个 ID。` : "实例 ID 不能为空。", e.target);
      }
      delete row.editId;
      e.target.removeAttribute("aria-invalid");
      row.id = e.target.value = value;
      for (const other of state.bots) {
        other.dependsOn = other.dependsOn.map((id) => id === oldId ? value : id);
      }
      for (const check of document.querySelectorAll("[data-struct-dep]")) {
        if (check.value !== oldId) continue;
        check.value = value;
        check.nextSibling.textContent = value;
      }
    } else if (e.target.dataset.structField === "gateMode") {
      row.gateMode = value;
    }
    state.selectedId = row.id;
    structuredError("");
    refreshStructuredPreview();
    return;
  }
  if (e.target.id === "struct-tpl-domain" && ui.structuredTpl) {
    ui.structuredTpl.domain = e.target.value;
    return;
  }

  // Template studio live editors
  if (e.target.dataset.tplStageVer && ui.templateDraft) {
    ui.templateDraft.stageVersions[e.target.dataset.tplStageVer] = Number(e.target.value);
    ui.templateDraft.dirty = true;
    render();
    return;
  }
  if (e.target.dataset.tplChoice && ui.templateDraft) {
    ui.templateDraft.choices[e.target.dataset.tplChoice] = e.target.value;
    ui.templateDraft.dirty = true;
    render();
    return;
  }
  if (e.target.dataset.tplNode && ui.templateDraft) {
    const val = e.target.value;
    ui.templateDraft.nodeId = val;
    ui.templateDraft.nodeStage = val ? e.target.dataset.tplNode : "";
    ui.templateDraft.dirty = true;
    render();
    return;
  }
  if (e.target.dataset.tplField && ui.templateDraft) {
    ui.templateDraft[e.target.dataset.tplField] = e.target.value;
    ui.templateDraft.dirty = true;
    if (e.target.tagName === "SELECT") render();
    return;
  }
});

document.addEventListener("input", (e) => {
  if (e.target.id === "find-bot") {
    ui.botQuery = e.target.value;
    const list = $(".bots-list");
    if (list) {
      const visible = filteredBots();
      list.innerHTML = visible.length
        ? visible.map((b) => renderBotRow(b, b.bot_id === ui.selectedBotId)).join("")
        : `<div class="await"><h2>没有匹配的 Bot</h2><p>调整搜索词，或新建自定义 Bot。</p></div>`;
    }
    return;
  }
  if (e.target.id === "struct-tpl-name" && ui.structuredTpl) {
    ui.structuredTpl.name = e.target.value;
    return;
  }
  if (e.target.id === "struct-tpl-note" && ui.structuredTpl) {
    ui.structuredTpl.note = e.target.value;
    return;
  }
  if (e.target.id === "tpl-prompt-input") {
    ui.promptTpl = { ...(ui.promptTpl || {}), prompt: e.target.value };
    return;
  }
  if (e.target.dataset.tplField && ui.templateDraft) {
    ui.templateDraft[e.target.dataset.tplField] = e.target.value;
    if (!ui.templateDraft.dirty) {
      ui.templateDraft.dirty = true;
      const banner = $("#tpl-dirty-banner");
      if (banner) banner.hidden = false;
      const pill = $("#tpl-dirty-pill");
      if (pill) pill.hidden = false;
      const topSave = $("#tpl-top-save");
      if (topSave) {
        topSave.classList.add("primary");
        topSave.innerHTML = `${icon("fork")}保存为新版本`;
      }
    }
    return;
  }
  if (e.target.id === "template-version") {
    ui.templateVersion = Number(e.target.value);
    ui.templateDraft = null;
    render();
  }
  if (e.target.id === "find-run") {
    ui.query = e.target.value;
    $("#runs").innerHTML = runList();
  }
  if (e.target.id === "run-state") {
    ui.stateFilter = e.target.value;
    if (["archived", "exported"].includes(ui.stateFilter)) ui.archived = true;
    render();
  }
  if (e.target.id === "past") {
    ui.archived = e.target.checked;
    render();
  }
});

function downloadJson(value, name) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }),
  );
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
}
