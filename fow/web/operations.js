"use strict";

function operationsView() {
  const items = ui.operations || [];
  const counts = items.reduce(
    (out, item) => {
      out[item.severity] = (out[item.severity] || 0) + 1;
      return out;
    },
    { critical: 0, warning: 0, info: 0 },
  );
  const activeFilter = ui.opsFilter || "all";
  const visible =
    activeFilter === "all" ? items : items.filter((item) => item.severity === activeFilter);
  const summary = items.length
    ? `${items.length} 项需要人工留意 · ${counts.critical} 项优先处理 · ${counts.warning} 项待确认或同步`
    : "本机没有待处理的运行异常";

  const filters = [
    ["all", "全部关注项", items.length, "pulse", ""],
    ["critical", "严重 / 阻断", counts.critical, "error", "is-critical"],
    ["warning", "待确认 / 待同步", counts.warning, "warn", "is-warning"],
    ["info", "运行中", counts.info, "clock", "is-info"],
  ];

  return `<section class="page operations-page">
    <div class="heading">
      <div>
        <h1>本机 Operations</h1>
        <p class="sub">只读取本地工作台与已记录的远端身份，不会自动提交、重试或改变任务。</p>
      </div>
      <div class="actions">
        <button class="plain" data-action="refresh">${icon("refresh")}刷新</button>
      </div>
    </div>
    <div class="ops-filters" role="group" aria-label="按告警级别筛选">
      ${filters
        .map(
          ([key, text, num, ic, cls]) =>
            `<button class="ops-filter-card ${cls} ${activeFilter === key ? "active" : ""}" data-ops-filter="${key}" aria-pressed="${activeFilter === key}"><span>${icon(ic)}${text}</span><strong>${num}</strong></button>`,
        )
        .join("")}
    </div>
    <div class="operations-summary">
      <strong>${esc(summary)}</strong>
      <small>${icon("database")} 最后读取来自本机 SQLite</small>
    </div>
    ${
      visible.length
        ? `<div class="operations-list">${visible.map(operationRow).join("")}</div>`
        : items.length
          ? `<div class="operations-empty"><span class="empty-mark">${icon("check")}</span><h2>当前筛选下没有告警项</h2><p>切换到「全部关注项」可查看其余 ${items.length} 项记录。</p><button data-ops-filter="all">查看全部 (${items.length})</button></div>`
          : `<div class="operations-empty"><span class="empty-mark">${icon("shield")}</span><h2>运行面保持清晰</h2><p>准备、同步、确认和失败的任务会在这里出现。进行中的本机执行仍可从全部任务打开。</p><button class="primary" data-view="home">${icon("grid")}查看全部任务</button></div>`
    }
  </section>`;
}

function operationRow(item) {
  const remote = item.remoteJob
    ? `Job ${esc(item.remoteJob)}`
    : item.remoteName
      ? esc(item.remoteName)
      : "未关联远端作业";
  const status = statuses[item.status] || item.status;
  const severityNames = { critical: "严重", warning: "需要注意", info: "信息" };
  const sevIcon = item.severity === "critical" ? "error" : item.severity === "warning" ? "warn" : "pulse";
  const work = byId(item.workId);
  const summary = work ? graphSummary(work) : [];
  const stageBar = summary.length
    ? `<div class="task-preview" aria-hidden="true"><div>${summary
        .slice(0, 9)
        .map((st) => `<i class="${st.state}" title="${esc(st.name)}"></i>`)
        .join("")}</div></div>`
    : "";
  return `<article class="operation-row ${esc(item.severity)}">
    <div class="operation-main">
      <span class="operation-icon-wrap" aria-hidden="true">${icon(sevIcon)}</span>
      <div>
        <button class="link operation-title" data-id="${esc(item.workId)}">${esc(item.title)}</button>
        <p><span class="sr">${severityNames[item.severity] || "信息"}：</span>${esc(item.reason)}</p>
        ${stageBar}
      </div>
    </div>
    <dl class="operation-meta">
      <div><dt>状态</dt><dd>${esc(status)}</dd></div>
      <div><dt>更新时间</dt><dd>${date(item.updatedAt)}</dd></div>
      <div><dt>远端身份</dt><dd><code>${remote}</code></dd></div>
    </dl>
    <button class="operation-action" data-id="${esc(item.workId)}">${esc(item.nextAction)} ${icon("right")}</button>
  </article>`;
}
