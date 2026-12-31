"use strict";

function initialMigrationsLimit() {
  try {
    const raw = new URLSearchParams(window.location.search).get("migrationsLimit");
    if (raw != null && raw.trim() !== "") return raw.trim();
  } catch (_) {}
  return 20;
}

function ensureProjectsState() {
  if (!ui.projectsState) {
    ui.projectsState = {
      loaded: false,
      loading: false,
      projects: [],
      projectsError: null,
      selectedProjectId: null,
      tasks: [],
      tasksLoadedFor: null,
      tasksLoading: false,
      tasksError: null,
      projectOverview: null,
      projectOverviewFor: null,
      projectOverviewLoading: false,
      projectOverviewError: null,
      projectOverviewRequestId: 0,
      createProjectOpen: false,
      createProjectError: null,
      projectDraft: { name: "", projectId: "", status: "active" },
      createTaskOpen: false,
      createTaskError: null,
      taskDraft: { title: "", taskId: "", status: "open" },
      lookupProjectId: "",
      lookupResult: null,
      lookupError: null,
      migrations: {
        loaded: false,
        loading: false,
        items: [],
        limit: initialMigrationsLimit(),
        hasMore: false,
        nextCursor: null,
        error: null,
      },
    };
  }
  return ui.projectsState;
}

async function loadProjectOverview(projectId, opts = {}) {
  const st = ensureProjectsState();
  if (!isProjectsTeamMode() || !projectId) {
    st.projectOverviewRequestId += 1;
    st.projectOverview = null;
    st.projectOverviewFor = null;
    st.projectOverviewLoading = false;
    st.projectOverviewError = null;
    return;
  }
  const requestId = ++st.projectOverviewRequestId;
  st.projectOverviewLoading = true;
  if (!opts.keepError) st.projectOverviewError = null;
  if (ui.view === "projects" && !opts.silentRender) render();
  try {
    const overview = await api(`/projects/${encodeURIComponent(projectId)}/overview`);
    if (requestId !== st.projectOverviewRequestId || st.selectedProjectId !== projectId) return;
    st.projectOverview = overview;
    st.projectOverviewFor = projectId;
    st.projectOverviewError = null;
  } catch (err) {
    if (requestId !== st.projectOverviewRequestId || st.selectedProjectId !== projectId) return;
    st.projectOverviewError = err;
    if (!opts.silentToast) {
      window.fowFeedback?.toastError?.(err, { title: "Project Overview load failed" });
    }
  } finally {
    if (requestId !== st.projectOverviewRequestId || st.selectedProjectId !== projectId) return;
    st.projectOverviewLoading = false;
    if (ui.view === "projects" && !opts.silentRender) render();
  }
}

function isProjectsTeamMode() {
  return Boolean(!ui.devMode && ui.team?.principal);
}

function isPendingParentItem(item) {
  if (!item || typeof item !== "object") return false;
  const status = String(item.status || "").trim().toLowerCase();
  const reason = String(
    item.reason ||
      item.migrationReason ||
      item.metadata?.migrationReason ||
      item.metadata?.reason ||
      "",
  )
    .trim()
    .toLowerCase();
  const migStatus = String(
    item.migrationStatus || item.metadata?.migrationStatus || "",
  )
    .trim()
    .toLowerCase();
  return (
    reason === "missing_parent" ||
    reason === "legacy_parent_unproven" ||
    item.missingParent === true ||
    item.missing_parent === true ||
    (status === "pending" && Boolean(reason || migStatus || !item.projectId)) ||
    migStatus === "pending"
  );
}

function renderPendingParentBadge(item) {
  if (!isPendingParentItem(item)) return "";
  return `<span class="pt-badge is-pending-parent" data-missing-parent="true">⚠ 待关联（missing_parent · pending）</span>`;
}

function renderProjectStatusBadge(status) {
  const raw = String(status || "active").trim().toLowerCase();
  if (raw === "archived") return '<span class="pt-badge is-archived">◫ 已归档</span>';
  if (raw === "pending") return '<span class="pt-badge is-pending-parent">⚠ 待关联 · pending</span>';
  return '<span class="pt-badge is-active">● 活跃</span>';
}

function renderTaskStatusBadge(status, item) {
  if (isPendingParentItem(item)) {
    return '<span class="pt-badge is-pending-parent" data-missing-parent="true">⚠ 待关联（missing_parent · pending）</span>';
  }
  const raw = String(status || "open").trim().toLowerCase();
  if (raw === "done" || raw === "completed") return '<span class="pt-badge is-done">✓ 已完成</span>';
  if (raw === "in_progress" || raw === "running") return '<span class="pt-badge is-running">◐ 进行中</span>';
  if (raw === "archived") return '<span class="pt-badge is-archived">◫ 已归档</span>';
  return '<span class="pt-badge is-open">○ 待办</span>';
}

function formatPtTimestamp(ts) {
  if (!ts) return "";
  try {
    return date(ts);
  } catch {
    return String(ts);
  }
}

async function loadProjectTasks(projectId, opts = {}) {
  const st = ensureProjectsState();
  if (!isProjectsTeamMode() || !projectId) {
    st.tasks = [];
    st.tasksLoadedFor = null;
    st.tasksError = null;
      st.projectOverview = null;
      st.projectOverviewFor = null;
      st.projectOverviewError = null;
    return;
  }
  st.tasksLoading = true;
  if (!opts.keepError) st.tasksError = null;
  if (ui.view === "projects" && !opts.silentRender) render();
  try {
    const data = await api(`/tasks?projectId=${encodeURIComponent(projectId)}`);
    const rawTasks = Array.isArray(data?.tasks) ? data.tasks : [];
    // Defensively scope displayed tasks to selected projectId while preserving any flagged missing_parent rows
    const scoped = rawTasks.filter(
      (t) =>
        t &&
        (t.projectId === projectId ||
          (isPendingParentItem(t) && (!t.projectId || t.projectId === projectId))),
    );
    st.tasks = scoped;
    st.tasksLoadedFor = projectId;
    st.tasksError = null;
  } catch (err) {
    st.tasksError = err;
    if (!opts.silentToast) {
      window.fowFeedback?.toastError?.(err, { title: "读取项目任务失败" });
    }
  } finally {
    st.tasksLoading = false;
    if (ui.view === "projects" && !opts.silentRender) render();
  }
}

async function loadPendingMigrations(opts = {}) {
  const st = ensureProjectsState();
  const m = st.migrations;
  if (!isProjectsTeamMode()) {
    m.loaded = false;
    m.items = [];
    m.hasMore = false;
    m.nextCursor = null;
    m.error = null;
    return;
  }
  const append = Boolean(opts.append);
  const limit = opts.limit != null ? opts.limit : m.limit;
  const cursor = opts.cursor !== undefined ? opts.cursor : append ? m.nextCursor : null;
  if (append && !cursor) return;

  m.loading = true;
  if (!opts.keepError) m.error = null;
  if (ui.view === "projects" && !opts.silentRender) render();

  const params = new URLSearchParams();
  if (limit != null && String(limit).trim() !== "") params.set("limit", String(limit).trim());
  if (cursor != null && String(cursor).trim() !== "") params.set("cursor", String(cursor).trim());
  const qs = params.toString();
  const path = qs ? `/migrations/pending?${qs}` : "/migrations/pending";

  try {
    const data = await api(path);
    const incoming = Array.isArray(data?.items) ? data.items : [];
    if (append) {
      const seen = new Set(m.items.map((item) => item.runId));
      const merged = [...m.items];
      for (const row of incoming) {
        if (row && !seen.has(row.runId)) {
          seen.add(row.runId);
          merged.push(row);
        }
      }
      m.items = merged;
    } else {
      m.items = incoming;
    }
    if (Number.isInteger(data?.limit)) m.limit = data.limit;
    m.hasMore = Boolean(data?.hasMore);
    m.nextCursor = data?.nextCursor || null;
    m.loaded = true;
    m.error = null;
  } catch (err) {
    // Strictly non-optimistic: preserve already-loaded items on error
    m.error = err;
    if (!opts.silentToast) {
      window.fowFeedback?.toastError?.(err, { title: "读取待关联历史运行失败" });
    }
  } finally {
    m.loading = false;
    if (ui.view === "projects" && !opts.silentRender) render();
  }
}

async function loadProjectsData(opts = {}) {
  const st = ensureProjectsState();
  if (!isProjectsTeamMode()) {
    st.loaded = false;
    st.projects = [];
    st.tasks = [];
    st.projectsError = null;
    st.tasksError = null;
    st.migrations.loaded = false;
    st.migrations.items = [];
    st.migrations.hasMore = false;
    st.migrations.nextCursor = null;
    st.migrations.error = null;
    return;
  }
  st.loading = true;
  if (!opts.keepError) st.projectsError = null;
  try {
    const data = await api("/projects");
    const projects = Array.isArray(data?.projects) ? data.projects : [];
    st.projects = projects;
    st.loaded = true;
    st.projectsError = null;
    if (
      st.selectedProjectId &&
      !projects.some((p) => p.projectId === st.selectedProjectId)
    ) {
      st.selectedProjectId = projects[0]?.projectId || null;
    } else if (!st.selectedProjectId && projects.length) {
      st.selectedProjectId = projects[0].projectId;
    }
    await Promise.all([
      st.selectedProjectId
        ? loadProjectTasks(st.selectedProjectId, {
            silentRender: true,
            silentToast: opts.silentToast,
          })
        : Promise.resolve().then(() => {
            st.tasks = [];
            st.tasksLoadedFor = null;
            st.tasksError = null;
          }),
      st.selectedProjectId
        ? loadProjectOverview(st.selectedProjectId, {
            silentRender: true,
            silentToast: opts.silentToast,
          })
        : Promise.resolve(),
      loadPendingMigrations({
        append: false,
        silentRender: true,
        silentToast: true,
      }),
    ]);
  } catch (err) {
    st.projectsError = err;
    st.loaded = true;
    if (!opts.silentToast) {
      window.fowFeedback?.toastError?.(err, { title: "读取团队项目失败" });
    }
  } finally {
    st.loading = false;
    if (ui.view === "projects" && !opts.silentRender) render();
  }
}

function renderProjectsLocalNotice() {
  return `<section class="page projects-page">
    <div class="heading">
      <div>
        <h1>项目与任务</h1>
        <p class="sub">团队级项目与任务归属由 Hub 权威托管，本地模式不执行假写入或本地降级。</p>
      </div>
    </div>
    <div class="await pt-local-notice" data-projects-local-notice="true" role="status">
      <h2>项目/任务归属管理仅在团队模式可用</h2>
      <p>项目/任务归属管理由团队 Hub 权威托管，请连接并登录团队模式后管理。在本地工作区下不会向 Hub 发送无效请求，也不会伪造归属记录。</p>
      <div class="actions" style="margin-top:12px">
        <button type="button" class="primary" data-view="settings">${icon("gear")}前往设置连接团队</button>
        <button type="button" class="plain" data-view="home">${icon("grid")}返回本地任务</button>
      </div>
    </div>
  </section>`;
}

function renderPendingMigrationsSection(st) {
  const m = st.migrations;
  const countLabel = m.loaded
    ? `${m.items.length}${m.hasMore ? "+" : ""} 条`
    : m.loading
      ? "加载中…"
      : "未加载";

  const errorHtml = m.error
    ? `<div id="pt-migrations-error" class="pt-inline-error" role="alert">${
        window.fowFeedback?.formatErrorHtml
          ? window.fowFeedback.formatErrorHtml(m.error, {
              retryAction: "refresh-pending-migrations",
            })
          : esc(m.error.message || "读取待关联历史运行失败")
      }</div>`
    : "";

  let bodyHtml = "";
  if (!m.loaded && m.loading && !m.items.length) {
    bodyHtml =
      window.fowFeedback?.skeletonHtml?.("table", 2) ||
      '<div class="event-empty">正在读取待关联历史运行记录…</div>';
  } else if (m.loaded && !m.error && !m.items.length) {
    bodyHtml = `<div class="await pt-empty" data-migrations-empty="true">
      <h3>当前团队无待关联的历史运行记录</h3>
      <p>团队 Hub 中暂无处于 <code>pending</code> 状态的未归属历史运行。</p>
    </div>`;
  } else if (m.items.length) {
    bodyHtml = `<div class="pt-migrations-list" id="pt-migrations-list" role="list">
      ${m.items
        .map((item) => {
          const statusText = item.status ? String(item.status) : "pending";
          const chips = [
            item.reason ? `<span class="pt-chip">reason: <code>${esc(item.reason)}</code></span>` : "",
            item.projectId ? `<span class="pt-chip">原始 projectId（未确认）: <code>${esc(item.projectId)}</code></span>` : "",
            item.taskId ? `<span class="pt-chip">原始 taskId（未确认）: <code>${esc(item.taskId)}</code></span>` : "",
            item.teamId ? `<span class="pt-chip">teamId: <code>${esc(item.teamId)}</code></span>` : "",
          ].filter(Boolean);
          return `<article class="pt-migration-card" data-migration-row="${esc(item.runId || "")}" role="listitem">
            <div class="spread">
              <div class="pt-task-title">
                <strong><code>${esc(item.runId || "")}</code></strong>
                <span class="pt-badge is-pending-parent" data-missing-parent="true">⚠ 待关联 · ${esc(statusText)}</span>
              </div>
              ${item.createdAt ? `<small class="pt-time">${esc(formatPtTimestamp(item.createdAt))}</small>` : ""}
            </div>
            ${chips.length ? `<div class="pt-meta-row">${chips.join("")}</div>` : ""}
          </article>`;
        })
        .join("")}
    </div>`;
  }

  const footerHtml =
    m.hasMore && m.nextCursor
      ? `<div class="pt-migrations-footer" id="pt-migrations-footer">
          <button type="button" class="plain" data-action="load-more-migrations">${icon("down")}加载更多</button>
          <small class="pt-time">按游标分页只读拉取，绝不伪造父级归属。</small>
        </div>`
      : m.loaded && m.items.length > 0 && !m.hasMore
        ? `<div class="pt-migrations-footer" id="pt-migrations-footer">
            <small class="pt-time" data-migrations-exhausted="true">已加载全部 ${m.items.length} 条待关联记录（无更多分页）。</small>
          </div>`
        : "";

  return `<section class="pt-col pt-migrations-section" id="pt-migrations-section" aria-label="待关联历史运行（只读）">
    <div class="spread pt-migrations-head">
      <div>
        <div class="title">
          <h2>${icon("clock")} 待关联历史运行（migrations/pending）</h2>
          <span class="ver-pill">${esc(countLabel)}</span>
          <span class="meta-chip">只读 · 团队隔离</span>
        </div>
        <p class="sub">展示团队 Hub 中尚未确认权威父级的历史运行记录；不提供伪造归属或本地回退，绝不以 <code>fow_run_index</code> 作为主表。</p>
      </div>
      <div class="actions">
        <button type="button" class="plain" data-action="refresh-pending-migrations">${icon("refresh")}刷新待关联</button>
      </div>
    </div>
    ${errorHtml}
    ${bodyHtml}
    ${footerHtml}
  </section>`;
}

function renderProjectOverviewSection(st, selected) {
  const overview = st.projectOverviewFor === selected?.projectId ? st.projectOverview : null;
  if (st.projectOverviewError) {
    return `<section class="project-overview-card" data-project-overview="error" role="alert">
      <h2>Project Overview</h2>
      <p>${esc(st.projectOverviewError.message || "Project Overview is unavailable")}</p>
    </section>`;
  }
  if (!overview) {
    return `<section class="project-overview-card" data-project-overview="loading" aria-busy="${st.projectOverviewLoading}">
      <h2>Project Overview</h2><p>${st.projectOverviewLoading ? "Loading project-owned records..." : "No project overview loaded."}</p>
    </section>`;
  }
  const features = Array.isArray(overview.features) ? overview.features : [];
  const statusCounts = Object.fromEntries(
    (overview.supportedFeatureStatuses || []).map((status) => [status, features.filter((item) => item?.status === status).length]),
  );
  const list = (items, empty) =>
    Array.isArray(items) && items.length
      ? `<ul>${items.map((item) => `<li>${esc(typeof item === "string" ? item : item?.title || item?.name || JSON.stringify(item))}</li>`).join("")}</ul>`
      : `<p class="sub">${empty}</p>`;
  return `<section class="project-overview-card" data-project-overview="ready" aria-label="Project Overview">
    <div class="spread"><div><h2>Project Overview</h2><p class="sub">Project-owned scope only. FOW maintenance records are excluded.</p></div><div class="actions"><span class="meta-chip">scope: project</span><button type="button" class="plain" data-action="refresh-project-overview">Refresh</button></div></div>
    <div class="project-overview-meta">
      <span><b>Owner</b> ${esc(overview.owner || "Not exposed")}</span>
      <span><b>Needs human</b> ${esc(Array.isArray(overview.needsHuman) ? overview.needsHuman.length : overview.needsHuman ? "yes" : "no")}</span>
      <span><b>Linked runs</b> ${Array.isArray(overview.runs) ? overview.runs.length : 0}</span>
    </div>
    <div class="project-status-strip" aria-label="Feature status counts">
      ${(overview.supportedFeatureStatuses || []).map((status) => `<span class="status-chip status-${esc(status)}"><b>${status}</b><em>${statusCounts[status] || 0}</em></span>`).join("")}
    </div>
    <div class="project-overview-grid">
      <section><h3>Backlog</h3>${list(overview.backlog, "No backlog items exposed by this project.")}</section>
      <section><h3>Evidence</h3>${list(overview.evidence, "No evidence exposed by this project.")}</section>
      <section><h3>Artifacts</h3>${list(overview.artifacts, "No artifacts exposed by this project.")}</section>
      <section><h3>Next actions</h3>${list(overview.nextActions, "No next actions exposed by this project.")}</section>
    </div>
  </section>`;
}

function projectsView() {
  if (!isProjectsTeamMode()) return renderProjectsLocalNotice();
  const st = ensureProjectsState();
  if (!st.loaded && !st.loading) {
    queueMicrotask(() => {
      if (ui.view === "projects" && isProjectsTeamMode() && !st.loaded && !st.loading) {
        loadProjectsData().catch(() => {});
      }
    });
  }
  const teamName = ui.team?.principal?.team || ui.team?.principal?.teamId || "团队";
  const roleName = ui.team?.principal?.role || "member";
  const selected =
    st.projects.find((p) => p.projectId === st.selectedProjectId) || null;

  const createProjectPanelHtml = st.createProjectOpen
    ? `<section class="pt-form-card" id="create-project-panel" aria-label="新建团队项目">
        <div class="spread">
          <h3>${icon("plus")} 新建团队项目（Hub 权威托管）</h3>
          <button type="button" class="plain" data-action="cancel-create-project">收起</button>
        </div>
        <div class="pt-form-grid">
          <label>
            <span>项目名称 <b aria-hidden="true">*</b></span>
            <input id="pt-proj-name" name="pt-proj-name" type="text" required placeholder="例如：Pallas Attention 性能攻坚" value="${esc(st.projectDraft.name)}" />
          </label>
          <label>
            <span>自定义项目 ID（可选）</span>
            <input id="pt-proj-id" name="pt-proj-id" type="text" placeholder="留空由 Hub 自动生成" value="${esc(st.projectDraft.projectId)}" />
          </label>
          <label>
            <span>初始状态</span>
            <select id="pt-proj-status" name="pt-proj-status">
              <option value="active" ${st.projectDraft.status !== "archived" ? "selected" : ""}>活跃（active）</option>
              <option value="archived" ${st.projectDraft.status === "archived" ? "selected" : ""}>已归档（archived）</option>
            </select>
          </label>
        </div>
        ${
          st.createProjectError
            ? `<div id="pt-create-project-error" class="pt-inline-error" role="alert">${
                window.fowFeedback?.formatErrorHtml
                  ? window.fowFeedback.formatErrorHtml(st.createProjectError, {
                      retryAction: "submit-create-project",
                    })
                  : esc(st.createProjectError.message || "创建项目失败")
              }</div>`
            : ""
        }
        <div class="actions">
          <button type="button" class="plain" data-action="cancel-create-project">取消</button>
          <button type="button" class="primary" data-action="submit-create-project">${icon("check")}创建项目</button>
        </div>
      </section>`
    : "";

  const projectsListHtml = st.projectsError
    ? `<div id="pt-projects-error" class="pt-inline-error" role="alert">${
        window.fowFeedback?.formatErrorHtml
          ? window.fowFeedback.formatErrorHtml(st.projectsError, {
              retryAction: "refresh-projects",
            })
          : esc(st.projectsError.message || "无法读取团队项目")
      }</div>`
    : !st.loaded
      ? window.fowFeedback?.skeletonHtml?.("cards", 3) || '<div class="event-empty">正在从团队 Hub 加载项目…</div>'
      : !st.projects.length
        ? `<div class="await pt-empty" data-projects-empty="true">
            <h3>当前团队尚无项目</h3>
            <p>项目用于归属与隔离团队任务，所有变更均由团队 Hub 持久化确认。</p>
            <button type="button" class="primary" data-action="toggle-create-project">${icon("plus")}新建项目</button>
          </div>`
        : `<div class="pt-list" role="list" id="pt-projects-list">
            ${st.projects
              .map((p) => {
                const active = selected && p.projectId === selected.projectId;
                return `<button type="button" class="pt-project-card ${active ? "is-selected" : ""}" data-project-select="${esc(p.projectId)}" aria-pressed="${active}">
                  <div class="spread">
                    <strong>${esc(p.name)}</strong>
                    ${renderProjectStatusBadge(p.status)}
                  </div>
                  ${renderPendingParentBadge(p)}
                  <div class="pt-meta-row">
                    <span class="pt-chip">projectId: <code>${esc(p.projectId)}</code></span>
                    ${p.teamId ? `<span class="pt-chip">teamId: <code>${esc(p.teamId)}</code></span>` : ""}
                  </div>
                  ${p.updatedAt ? `<small class="pt-time">更新于 ${esc(formatPtTimestamp(p.updatedAt))}</small>` : ""}
                </button>`;
              })
              .join("")}
          </div>`;

  const lookupBlockHtml = `<section class="pt-lookup-box" aria-label="按项目 ID 直查 Hub">
    <div class="pt-lookup-row">
      <input id="pt-lookup-project-id" name="pt-lookup-project-id" type="text" placeholder="按 projectId 直查 Hub（验证权限与归属）" value="${esc(st.lookupProjectId)}" />
      <button type="button" class="plain" data-action="lookup-project-id">${icon("search")}直查项目</button>
    </div>
    ${
      st.lookupError
        ? `<div id="pt-lookup-error" class="pt-inline-error" role="alert">${
            window.fowFeedback?.formatErrorHtml
              ? window.fowFeedback.formatErrorHtml(st.lookupError, {
                  retryAction: "lookup-project-id",
                })
              : esc(st.lookupError.message || "项目直查失败")
          }</div>`
        : st.lookupResult
          ? `<div id="pt-lookup-result" class="pt-lookup-result" role="status">
              <div class="spread">
                <strong>${esc(st.lookupResult.name)}</strong>
                ${renderProjectStatusBadge(st.lookupResult.status)}
              </div>
              <div class="pt-meta-row">
                <span class="pt-chip">projectId: <code>${esc(st.lookupResult.projectId)}</code></span>
                <span class="pt-chip">teamId: <code>${esc(st.lookupResult.teamId || "—")}</code></span>
              </div>
            </div>`
          : ""
    }
  </section>`;

  const createTaskPanelHtml =
    selected && st.createTaskOpen
      ? `<section class="pt-form-card" id="create-task-panel" aria-label="新建归属任务">
          <div class="spread">
            <h3>${icon("plus")} 新建任务（归属当前项目）</h3>
            <button type="button" class="plain" data-action="cancel-create-task">收起</button>
          </div>
          <p class="sub">目标归属：<b>${esc(selected.name)}</b> · projectId <code>${esc(selected.projectId)}</code> · teamId <code>${esc(selected.teamId || teamName)}</code></p>
          <div class="pt-form-grid">
            <label>
              <span>任务标题 <b aria-hidden="true">*</b></span>
              <input id="pt-task-title" name="pt-task-title" type="text" required placeholder="例如：FlashAttention Tile=64 回归验证" value="${esc(st.taskDraft.title)}" />
            </label>
            <label>
              <span>自定义任务 ID（可选）</span>
              <input id="pt-task-id" name="pt-task-id" type="text" placeholder="留空由 Hub 自动生成" value="${esc(st.taskDraft.taskId)}" />
            </label>
            <label>
              <span>状态</span>
              <select id="pt-task-status" name="pt-task-status">
                <option value="open" ${st.taskDraft.status === "open" ? "selected" : ""}>待办（open）</option>
                <option value="in_progress" ${st.taskDraft.status === "in_progress" ? "selected" : ""}>进行中（in_progress）</option>
                <option value="done" ${st.taskDraft.status === "done" ? "selected" : ""}>已完成（done）</option>
              </select>
            </label>
          </div>
          ${
            st.createTaskError
              ? `<div id="pt-create-task-error" class="pt-inline-error" role="alert">${
                  window.fowFeedback?.formatErrorHtml
                    ? window.fowFeedback.formatErrorHtml(st.createTaskError, {
                        retryAction: "submit-create-task",
                      })
                    : esc(st.createTaskError.message || "创建任务失败")
                }</div>`
              : ""
          }
          <div class="actions">
            <button type="button" class="plain" data-action="cancel-create-task">取消</button>
            <button type="button" class="primary" data-action="submit-create-task">${icon("check")}创建任务</button>
          </div>
        </section>`
      : "";

  let tasksColHtml = "";
  if (!selected) {
    tasksColHtml = `<div class="await pt-empty">
      <h3>选择左侧项目以查看归属任务</h3>
      <p>选中项目后将向团队 Hub 查询 <code>GET /api/v2/tasks?projectId=...</code> 并展示权威归属列表。</p>
    </div>`;
  } else {
    const tasksBodyHtml = st.tasksError
      ? `<div id="pt-tasks-error" class="pt-inline-error" role="alert">${
          window.fowFeedback?.formatErrorHtml
            ? window.fowFeedback.formatErrorHtml(st.tasksError, {
                retryAction: "refresh-project-tasks",
              })
            : esc(st.tasksError.message || "读取项目任务失败")
        }</div>`
      : st.tasksLoading && st.tasksLoadedFor !== selected.projectId
        ? window.fowFeedback?.skeletonHtml?.("table", 3) || '<div class="event-empty">正在加载该项目下的任务…</div>'
        : !st.tasks.length
          ? `<div class="await pt-empty" data-tasks-empty="true">
              <h3>该项目下尚无任务</h3>
              <p>新建任务将显式归属至 projectId <code>${esc(selected.projectId)}</code>（teamId <code>${esc(selected.teamId || teamName)}</code>）。</p>
              <button type="button" class="primary" data-action="toggle-create-task">${icon("plus")}新建任务（归属当前项目）</button>
            </div>`
          : `<div class="pt-task-list" id="pt-tasks-list" role="list">
              ${st.tasks
                .map((t) => {
                  const pendingParent = isPendingParentItem(t);
                  const nextStatus = String(t.status || "").toLowerCase() === "done" ? "open" : "done";
                  return `<article class="pt-task-card ${pendingParent ? "is-pending-parent-card" : ""}" data-task-row="${esc(t.taskId)}">
                    <div class="spread">
                      <div class="pt-task-title">
                        <strong>${esc(t.title)}</strong>
                        ${renderTaskStatusBadge(t.status, t)}
                      </div>
                      <button type="button" class="plain" data-task-toggle-status="${esc(t.taskId)}" data-next-status="${nextStatus}">${nextStatus === "done" ? "标记完成" : "重新打开"}</button>
                    </div>
                    ${
                      pendingParent
                        ? `<p class="pt-pending-note" data-missing-parent-note="true">⚠ 待关联（missing_parent · pending）：历史运行未确认权威父级，绝不以 fow_run_index 作为主表或伪造父项目。</p>`
                        : ""
                    }
                    <div class="pt-meta-row">
                      <span class="pt-chip">taskId: <code>${esc(t.taskId)}</code></span>
                      ${t.projectId ? `<span class="pt-chip" data-task-project-id="${esc(t.projectId)}">projectId: <code>${esc(t.projectId)}</code></span>` : ""}
                      ${t.teamId ? `<span class="pt-chip" data-task-team-id="${esc(t.teamId)}">teamId: <code>${esc(t.teamId)}</code></span>` : ""}
                      ${t.accountId ? `<span class="pt-chip">accountId: <code>${esc(t.accountId)}</code></span>` : ""}
                    </div>
                    ${t.updatedAt ? `<small class="pt-time">更新于 ${esc(formatPtTimestamp(t.updatedAt))}</small>` : ""}
                  </article>`;
                })
                .join("")}
            </div>`;

    const nextProjStatus = String(selected.status || "").toLowerCase() === "archived" ? "active" : "archived";
    tasksColHtml = `${renderProjectOverviewSection(st, selected)}<div class="pt-tasks-header">
        <div>
          <div class="title">
            <h2>${esc(selected.name)}</h2>
            ${renderProjectStatusBadge(selected.status)}
          </div>
          <div class="pt-meta-row">
            <span class="pt-chip">projectId: <code>${esc(selected.projectId)}</code></span>
            ${selected.teamId ? `<span class="pt-chip">teamId: <code>${esc(selected.teamId)}</code></span>` : ""}
            <span class="pt-chip">当前列表 ${st.tasks.length} 项</span>
          </div>
        </div>
        <div class="actions">
          <button type="button" class="plain" data-action="toggle-project-status" data-project-id="${esc(selected.projectId)}" data-next-status="${nextProjStatus}">${nextProjStatus === "archived" ? "归档项目" : "恢复活跃"}</button>
          <button type="button" class="plain" data-action="refresh-project-tasks">${icon("refresh")}刷新任务</button>
          <button type="button" class="primary" data-action="toggle-create-task">${icon("plus")}新建任务（归属当前项目）</button>
        </div>
      </div>
      ${createTaskPanelHtml}
      ${tasksBodyHtml}`;
  }

  return `<section class="page projects-page">
    <div class="heading">
      <div>
        <div class="title">
          <h1>项目与任务</h1>
          <span class="ver-pill">${esc(teamName)}</span>
          <span class="meta-chip">角色：${esc(roleName)}</span>
        </div>
        <p class="sub">团队 Hub 权威托管项目与任务归属；所有写操作等待 Hub 确认回执，非 2xx 错误完整保留输入并显示错误来源。</p>
      </div>
      <div class="actions">
        <button type="button" class="plain" data-action="refresh-projects">${icon("refresh")}刷新项目</button>
        <button type="button" class="primary" data-action="toggle-create-project">${icon("plus")}新建项目</button>
      </div>
    </div>
    ${createProjectPanelHtml}
    <div class="projects-workbench">
      <section class="pt-col pt-projects-col" aria-label="团队项目列表">
        <div class="spread pt-col-head">
          <h2>${icon("layers")} 团队项目 <span class="ver-pill">${st.projects.length}</span></h2>
        </div>
        ${lookupBlockHtml}
        ${projectsListHtml}
      </section>
      <section class="pt-col pt-tasks-col" aria-label="当前项目任务列表">
        ${tasksColHtml}
      </section>
    </div>
    ${renderPendingMigrationsSection(st)}
  </section>`;
}

function syncDraftsFromDom() {
  const st = ensureProjectsState();
  const pName = $("#pt-proj-name");
  if (pName) st.projectDraft.name = pName.value;
  const pId = $("#pt-proj-id");
  if (pId) st.projectDraft.projectId = pId.value;
  const pStatus = $("#pt-proj-status");
  if (pStatus) st.projectDraft.status = pStatus.value;

  const tTitle = $("#pt-task-title");
  if (tTitle) st.taskDraft.title = tTitle.value;
  const tId = $("#pt-task-id");
  if (tId) st.taskDraft.taskId = tId.value;
  const tStatus = $("#pt-task-status");
  if (tStatus) st.taskDraft.status = tStatus.value;

  const lookup = $("#pt-lookup-project-id");
  if (lookup) st.lookupProjectId = lookup.value;
}

document.addEventListener("input", (event) => {
  const id = event.target?.id;
  if (!id || !id.startsWith("pt-")) return;
  syncDraftsFromDom();
});

document.addEventListener("change", (event) => {
  const id = event.target?.id;
  if (!id || !id.startsWith("pt-")) return;
  syncDraftsFromDom();
});

async function handleProjectsAction(el) {
  const st = ensureProjectsState();
  const d = el.dataset || {};

  if (d.projectSelect != null) {
    syncDraftsFromDom();
    const pid = d.projectSelect;
    st.selectedProjectId = pid;
    st.createTaskError = null;
    st.tasksError = null;
    st.projectOverviewRequestId += 1;
    st.projectOverview = null;
    st.projectOverviewFor = null;
    st.projectOverviewLoading = false;
    st.projectOverviewError = null;
    render();
    await Promise.all([loadProjectTasks(pid), loadProjectOverview(pid)]);
    return true;
  }

  if (d.taskToggleStatus != null) {
    syncDraftsFromDom();
    const tid = d.taskToggleStatus;
    const nextStatus = d.nextStatus || "done";
    try {
      await api(`/tasks/${encodeURIComponent(tid)}`, { status: nextStatus });
      window.fowFeedback?.toast?.({
        variant: "ok",
        message: `已更新任务状态为 ${nextStatus === "done" ? "已完成" : "待办"}。`,
      });
      await loadProjectTasks(st.selectedProjectId, { silentToast: true });
    } catch (err) {
      st.tasksError = err;
      window.fowFeedback?.toastError?.(err, { title: "更新任务状态失败" });
      render();
    }
    return true;
  }

  switch (d.action) {
    case "refresh-projects":
      syncDraftsFromDom();
      await loadProjectsData();
      if (!st.projectsError) {
        window.fowFeedback?.toast?.({ variant: "ok", message: "已从团队 Hub 同步项目与任务。" });
      }
      return true;

    case "refresh-project-tasks":
      syncDraftsFromDom();
      await loadProjectTasks(st.selectedProjectId);
      if (!st.tasksError) {
        window.fowFeedback?.toast?.({ variant: "ok", message: "已刷新当前项目的任务列表。" });
      }
      return true;

    case "refresh-project-overview":
      syncDraftsFromDom();
      await loadProjectOverview(st.selectedProjectId);
      return true;

    case "refresh-pending-migrations":
      syncDraftsFromDom();
      await loadPendingMigrations({ append: false });
      if (!st.migrations.error) {
        window.fowFeedback?.toast?.({ variant: "ok", message: "已刷新待关联历史运行列表。" });
      }
      return true;

    case "load-more-migrations":
      syncDraftsFromDom();
      await loadPendingMigrations({ append: true, cursor: st.migrations.nextCursor });
      return true;

    case "toggle-create-project":
      syncDraftsFromDom();
      st.createProjectOpen = !st.createProjectOpen;
      st.createProjectError = null;
      render();
      if (st.createProjectOpen) $("#pt-proj-name")?.focus();
      return true;

    case "cancel-create-project":
      syncDraftsFromDom();
      st.createProjectOpen = false;
      st.createProjectError = null;
      render();
      return true;

    case "submit-create-project": {
      syncDraftsFromDom();
      const name = String(st.projectDraft.name || "").trim();
      const projectId = String(st.projectDraft.projectId || "").trim();
      const status = String(st.projectDraft.status || "active").trim();
      if (!name) {
        st.createProjectError = new Error("请填写项目名称。");
        render();
        $("#pt-proj-name")?.focus();
        return true;
      }
      const payload = { name, status };
      if (projectId) payload.projectId = projectId;
      try {
        const created = await api("/projects", payload);
        st.createProjectError = null;
        st.createProjectOpen = false;
        st.projectDraft = { name: "", projectId: "", status: "active" };
        if (created?.projectId) st.selectedProjectId = created.projectId;
        await loadProjectsData({ silentToast: true });
        window.fowFeedback?.toast?.({
          variant: "ok",
          message: `已创建项目「${created?.name || name}」（${created?.projectId || ""}）。`,
        });
      } catch (err) {
        // Strictly non-optimistic: keep panel open and preserve all typed inputs
        st.createProjectOpen = true;
        st.createProjectError = err;
        window.fowFeedback?.toastError?.(err, { title: "创建项目失败" });
        render();
      }
      return true;
    }

    case "toggle-project-status": {
      syncDraftsFromDom();
      const pid = d.projectId || st.selectedProjectId;
      const nextStatus = d.nextStatus || "archived";
      if (!pid) return true;
      try {
        await api(`/projects/${encodeURIComponent(pid)}`, { status: nextStatus });
        await loadProjectsData({ silentToast: true });
        window.fowFeedback?.toast?.({
          variant: "ok",
          message: `项目状态已更新为 ${nextStatus === "archived" ? "已归档" : "活跃"}。`,
        });
      } catch (err) {
        st.projectsError = err;
        window.fowFeedback?.toastError?.(err, { title: "更新项目状态失败" });
        render();
      }
      return true;
    }

    case "lookup-project-id": {
      syncDraftsFromDom();
      const pid = String(st.lookupProjectId || "").trim();
      if (!pid) {
        st.lookupError = new Error("请输入要直查的 projectId。");
        st.lookupResult = null;
        render();
        return true;
      }
      st.lookupError = null;
      st.lookupResult = null;
      try {
        const proj = await api(`/projects/${encodeURIComponent(pid)}`);
        st.lookupResult = proj;
        st.lookupError = null;
        window.fowFeedback?.toast?.({
          variant: "ok",
          message: `已校验项目「${proj?.name || pid}」（teamId: ${proj?.teamId || "—"}）。`,
        });
      } catch (err) {
        // Strictly non-optimistic: zero fake/cached fallback
        st.lookupResult = null;
        st.lookupError = err;
        window.fowFeedback?.toastError?.(err, { title: "直查项目失败" });
      }
      render();
      return true;
    }

    case "toggle-create-task":
      syncDraftsFromDom();
      st.createTaskOpen = !st.createTaskOpen;
      st.createTaskError = null;
      render();
      if (st.createTaskOpen) $("#pt-task-title")?.focus();
      return true;

    case "cancel-create-task":
      syncDraftsFromDom();
      st.createTaskOpen = false;
      st.createTaskError = null;
      render();
      return true;

    case "submit-create-task": {
      syncDraftsFromDom();
      const pid = st.selectedProjectId;
      const title = String(st.taskDraft.title || "").trim();
      const taskId = String(st.taskDraft.taskId || "").trim();
      const status = String(st.taskDraft.status || "open").trim();
      if (!pid) {
        st.createTaskError = new Error("请先选择归属项目。");
        render();
        return true;
      }
      if (!title) {
        st.createTaskError = new Error("请填写任务标题。");
        render();
        $("#pt-task-title")?.focus();
        return true;
      }
      const payload = { title, status };
      if (taskId) payload.taskId = taskId;
      try {
        const created = await api(`/projects/${encodeURIComponent(pid)}/tasks`, payload);
        st.createTaskError = null;
        st.createTaskOpen = false;
        st.taskDraft = { title: "", taskId: "", status: "open" };
        await loadProjectTasks(pid, { silentToast: true });
        window.fowFeedback?.toast?.({
          variant: "ok",
          message: `已创建任务「${created?.title || title}」（归属 ${created?.projectId || pid}）。`,
        });
      } catch (err) {
        // Strictly non-optimistic: keep panel open and preserve all typed inputs
        st.createTaskOpen = true;
        st.createTaskError = err;
        window.fowFeedback?.toastError?.(err, { title: "创建任务失败" });
        render();
      }
      return true;
    }

    default:
      return false;
  }
}

window.projectsView = projectsView;
window.loadProjectsData = loadProjectsData;
window.loadProjectTasks = loadProjectTasks;
window.loadProjectOverview = loadProjectOverview;
window.loadPendingMigrations = loadPendingMigrations;
window.handleProjectsAction = handleProjectsAction;
window.isPendingParentItem = isPendingParentItem;
window.renderPendingParentBadge = renderPendingParentBadge;
