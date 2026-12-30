"use strict";
/* Frame Our Work — Wave 1 Reusable Feedback, Error Attribution & Waiting-State Primitives
 *
 * Exported on window.fowFeedback:
 *   - toast(opts)                 Global visible Toast queue (+ aria-live #notice sync)
 *   - dismissToast(id)
 *   - classifyError(err, ctx)     Structured error-source attribution (本机 Key / 团队 Hub / 本地服务 / 任务本身)
 *   - formatErrorHtml(err, ctx)   Inline error banner HTML with source badge & HTTP status
 *   - withButtonSpinner(el, fn)   In-place icon spinner (locked width, >=640ms full-circle rotation)
 *   - createDelayedLoader(el, o)  Standalone loader (>=300ms delay, >=500ms min stay)
 *   - skeletonHtml(kind, count)   Dual-theme skeleton markup
 *   - runWithSkeleton(opts)       Delayed skeleton ONLY on initial/switch load, never on polling
 *   - revealStaggered(root, sel)  40ms staggered row reveal (disabled under reduced-motion)
 *   - renderProgressCard(opts)    Determinate (done/total) & Indeterminate (steps + elapsed, no fake ETA)
 *   - mountProgressTimers(root)   Live elapsed timer for indeterminate progress cards
 *   - runOptimistic(opts)         Strictly for low-risk pure-local UI actions ONLY (rollback + Toast retry)
 *   - prefersReducedMotion()
 */

(function () {
  const SPINNER_CYCLE_MS = 640;
  const LOADER_DELAY_MS = 300;
  const LOADER_MIN_STAY_MS = 500;
  const STAGGER_STEP_MS = 40;
  const MAX_TOASTS = 5;

  let toastSeq = 0;
  const activeToasts = new Map();
  let progressTicker = null;

  function escHtml(value) {
    return String(value ?? "").replace(
      /[&<>"']/g,
      (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch],
    );
  }

  function prefersReducedMotion() {
    try {
      return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    } catch (_) {
      return false;
    }
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
  }

  /* -----------------------------------------------------------------------
   * 1. Error Attribution (aligns with server contract: source + upstreamStatus)
   * ----------------------------------------------------------------------- */
  const SOURCE_MAP = {
    local_key: { code: "local_key", label: "本机 Key", tone: "warn" },
    provider: { code: "local_key", label: "本机 Key", tone: "warn" },
    provider_key: { code: "local_key", label: "本机 Key", tone: "warn" },
    model_key: { code: "local_key", label: "本机 Key", tone: "warn" },
    hub: { code: "hub", label: "团队 Hub", tone: "info" },
    team_hub: { code: "hub", label: "团队 Hub", tone: "info" },
    remote: { code: "hub", label: "团队 Hub", tone: "info" },
    server: { code: "hub", label: "团队 Hub", tone: "info" },
    upstream: { code: "hub", label: "团队 Hub", tone: "info" },
    local_service: { code: "local_service", label: "本地服务", tone: "err" },
    local: { code: "local_service", label: "本地服务", tone: "err" },
    daemon: { code: "local_service", label: "本地服务", tone: "err" },
    task: { code: "task", label: "任务本身", tone: "err" },
    work: { code: "task", label: "任务本身", tone: "err" },
    run: { code: "task", label: "任务本身", tone: "err" },
    validation: { code: "task", label: "任务本身", tone: "warn" },
  };

  function classifyError(err, ctx = {}) {
    const e = err && typeof err === "object" ? err : { message: String(err || "请求未完成") };
    const status = Number.isFinite(Number(e.status)) ? Number(e.status) : null;
    const upstreamStatus = Number.isFinite(Number(e.upstreamStatus ?? e.upstream_status))
      ? Number(e.upstreamStatus ?? e.upstream_status)
      : null;
    const path = String(e.path || ctx.path || "");
    const rawSource = String(e.source || ctx.source || "").trim().toLowerCase();
    const message = String(e.message || "").trim() || "请求未完成，请查看详情后重试。";

    let info = null;
    if (rawSource && SOURCE_MAP[rawSource]) {
      info = { ...SOURCE_MAP[rawSource] };
    } else if (rawSource) {
      info = { code: rawSource, label: String(e.source || ctx.source), tone: "err" };
    }

    if (!info) {
      const isModelPath = /^\/(models|providers)|\/propose$|\/diagnose$/.test(path);
      const isTeamPath = /^\/(server|skypilot)/.test(path) || Boolean(ctx.teamContext);
      const isNetworkFail = status === 0 || (status === null && (e.name === "TypeError" || /failed to fetch|network/i.test(message)));

      if (isNetworkFail) {
        info = { code: "local_service", label: "本地服务", tone: "err" };
      } else if (isModelPath && (status === 401 || status === 403 || status === 429 || /api key|token|quota|unauthorized|rate limit/i.test(message))) {
        info = { code: "local_key", label: "本机 Key", tone: "warn" };
      } else if (isTeamPath && status != null) {
        if (status >= 502 && status <= 504) {
          info = { code: "hub", label: "团队 Hub · 网关/传输", tone: "warn" };
        } else if (status === 401 || status === 403 || status === 404) {
          info = { code: "hub", label: "团队 Hub", tone: "info" };
        } else {
          info = { code: "hub", label: "团队 Hub", tone: "err" };
        }
      } else if (status === 401 || status === 429) {
        info = isModelPath
          ? { code: "local_key", label: "本机 Key", tone: "warn" }
          : { code: "hub", label: "团队 Hub", tone: "info" };
      } else if (status === 403 || status === 404) {
        const teamActive = typeof ui !== "undefined" && Boolean(ui?.team);
        if (teamActive && /^\/(bots|runs|works|templates)/.test(path)) {
          info = { code: "hub", label: "团队 Hub", tone: "info" };
        } else if (/bot|同步|团队|权限/i.test(message) && teamActive) {
          info = { code: "hub", label: "团队 Hub", tone: "info" };
        } else {
          info = { code: "task", label: "任务本身", tone: "warn" };
        }
      } else if (status === 400 || status === 409 || status === 422) {
        info = { code: "task", label: "任务本身", tone: "warn" };
      } else if (status != null && status >= 500) {
        info =
          status >= 502 && status <= 504
            ? { code: "hub", label: "团队 Hub · 传输/网关", tone: "warn" }
            : { code: "local_service", label: "本地服务", tone: "err" };
      } else {
        info = { code: "unknown", label: "未知/其他错误", tone: "err" };
      }
    }

    const statusTag =
      status != null && status > 0
        ? upstreamStatus != null
          ? upstreamStatus !== status
            ? `HTTP ${status} · 上游 ${upstreamStatus}`
            : `HTTP ${status} (上游 ${upstreamStatus})`
          : `HTTP ${status}`
        : upstreamStatus != null
          ? `上游 ${upstreamStatus}`
          : status === 0
            ? "连接中断"
            : "";

    return {
      sourceCode: info.code,
      sourceLabel: info.label,
      tone: info.tone,
      status,
      upstreamStatus,
      statusTag,
      message,
    };
  }

  function formatErrorHtml(err, ctx = {}) {
    const meta = classifyError(err, ctx);
    const retryBtn = ctx.retryAction
      ? `<button type="button" class="plain fow-err-retry" data-action="${escHtml(ctx.retryAction)}"${ctx.retryAttrs ? " " + ctx.retryAttrs : ""}>重试</button>`
      : "";
    return `<div class="fow-err-banner" data-error-source="${escHtml(meta.sourceCode)}">
      <div class="fow-err-meta">
        <span class="fow-source-badge is-${escHtml(meta.sourceCode)}">✕ ${escHtml(meta.sourceLabel)}</span>
        ${meta.statusTag ? `<code class="fow-status-code">${escHtml(meta.statusTag)}</code>` : ""}
      </div>
      <span class="fow-err-msg">${escHtml(meta.message)}</span>
      ${retryBtn}
    </div>`;
  }

  /* -----------------------------------------------------------------------
   * 2. Global Visible Toast Queue (+ #notice aria-live sync)
   * ----------------------------------------------------------------------- */
  const VARIANT_META = {
    ok: { symbol: "✓", label: "成功", defaultMs: 4200 },
    info: { symbol: "ℹ", label: "提示", defaultMs: 4200 },
    warn: { symbol: "⚠", label: "注意", defaultMs: 6000 },
    err: { symbol: "✕", label: "错误", defaultMs: 0 },
  };

  function ensureToastStack() {
    let stack = document.getElementById("fow-toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "fow-toast-stack";
      stack.className = "fow-toast-stack";
      stack.setAttribute("role", "region");
      stack.setAttribute("aria-label", "操作反馈通知");
      document.body.appendChild(stack);
    }
    return stack;
  }

  function dismissToast(id) {
    const entry = activeToasts.get(id);
    if (!entry) return;
    clearTimeout(entry.timer);
    activeToasts.delete(id);
    const el = entry.el;
    if (!el || !el.parentNode) return;
    if (prefersReducedMotion()) {
      el.remove();
      return;
    }
    el.classList.add("is-leaving");
    setTimeout(() => el.remove(), 180);
  }

  function toast(opts = {}) {
    const o = typeof opts === "string" ? { message: opts, variant: "info" } : opts;
    const variant = VARIANT_META[o.variant] ? o.variant : "info";
    const meta = VARIANT_META[variant];
    const message = String(o.message || "").trim();
    if (!message) return null;

    if (o.key) {
      dismissByKey(o.key);
    }
    const stack = ensureToastStack();
    while (activeToasts.size >= MAX_TOASTS) {
      const oldestKey = activeToasts.keys().next().value;
      dismissToast(oldestKey);
    }

    const id = `toast-${++toastSeq}`;
    const el = document.createElement("div");
    el.className = `fow-toast is-${variant}`;
    el.dataset.toastId = id;
    if (o.key) el.dataset.toastKey = String(o.key);
    el.dataset.toastVariant = variant;
    el.setAttribute("role", variant === "err" ? "alert" : "status");
    el.setAttribute("aria-live", variant === "err" ? "assertive" : "polite");

    const sourceBadgeHtml = o.sourceLabel
      ? `<span class="fow-source-badge is-${escHtml(o.sourceCode || "task")}">${escHtml(o.sourceLabel)}</span>`
      : "";
    const statusCodeHtml = o.statusTag ? `<code class="fow-status-code">${escHtml(o.statusTag)}</code>` : "";
    const titleHtml = o.title ? `<strong class="fow-toast-title">${escHtml(o.title)}</strong>` : "";

    el.innerHTML = `<div class="fow-toast-head">
        <span class="fow-toast-kind" aria-hidden="true">${meta.symbol}</span>
        <span class="fow-toast-kind-text">${escHtml(meta.label)}</span>
        ${sourceBadgeHtml}
        ${statusCodeHtml}
        <button type="button" class="fow-toast-close" aria-label="关闭通知">×</button>
      </div>
      <div class="fow-toast-body">
        ${titleHtml}
        <p class="fow-toast-msg">${escHtml(message)}</p>
      </div>
      ${o.action && o.action.label ? `<div class="fow-toast-actions"><button type="button" class="fow-toast-act">${escHtml(o.action.label)}</button></div>` : ""}`;

    el.querySelector(".fow-toast-close")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      dismissToast(id);
    });

    if (o.action && typeof o.action.onClick === "function") {
      el.querySelector(".fow-toast-act")?.addEventListener("click", (ev) => {
        ev.stopPropagation();
        dismissToast(id);
        o.action.onClick();
      });
    }

    stack.appendChild(el);

    // Sync screen-reader live region
    const notice = document.getElementById("notice");
    if (notice) {
      const prefix = o.sourceLabel ? `[${o.sourceLabel}${o.statusTag ? " " + o.statusTag : ""}] ` : "";
      notice.textContent = `${prefix}${message}`;
    }

    const duration =
      o.persistent === true
        ? 0
        : Number.isFinite(Number(o.durationMs))
          ? Number(o.durationMs)
          : meta.defaultMs;

    const entry = { id, key: o.key ? String(o.key) : null, el, timer: null, duration };
    const startTimer = () => {
      if (entry.duration > 0) {
        clearTimeout(entry.timer);
        entry.timer = setTimeout(() => dismissToast(id), entry.duration);
      }
    };
    if (duration > 0) {
      startTimer();
      el.addEventListener("mouseenter", () => clearTimeout(entry.timer));
      el.addEventListener("mouseleave", startTimer);
      el.addEventListener("focusin", () => clearTimeout(entry.timer));
      el.addEventListener("focusout", startTimer);
    }
    activeToasts.set(id, entry);
    return id;
  }

  function dismissByKey(key) {
    if (!key) return;
    const k = String(key);
    for (const [id, entry] of [...activeToasts.entries()]) {
      if (entry.key === k) dismissToast(id);
    }
  }

  function toastError(err, ctx = {}) {
    const info = classifyError(err, ctx);
    return toast({
      key: ctx.toastKey || null,
      variant: "err",
      title: ctx.title || "",
      message: info.message,
      sourceCode: info.sourceCode,
      sourceLabel: info.sourceLabel,
      statusTag: info.statusTag,
      action: ctx.onRetry ? { label: ctx.retryLabel || "重试", onClick: ctx.onRetry } : null,
      persistent: ctx.persistent !== false,
    });
  }

  /* -----------------------------------------------------------------------
   * 3. In-Place Button Spinner (locked width, >=640ms full circle stop)
   * ----------------------------------------------------------------------- */
  async function withButtonSpinner(buttonEl, asyncFn) {
    if (!buttonEl || typeof asyncFn !== "function") {
      return typeof asyncFn === "function" ? asyncFn() : undefined;
    }
    const reduced = prefersReducedMotion();
    const rect = buttonEl.getBoundingClientRect();
    const prevMinWidth = buttonEl.style.minWidth;
    if (rect.width > 0) {
      buttonEl.style.minWidth = `${Math.ceil(rect.width)}px`;
    }

    let injectedSpinner = null;
    const existingIcon = buttonEl.querySelector(".icon");
    if (!existingIcon) {
      injectedSpinner = document.createElement("span");
      injectedSpinner.className = "fow-inline-spinner";
      injectedSpinner.setAttribute("aria-hidden", "true");
      buttonEl.prepend(injectedSpinner);
    }

    buttonEl.classList.add("is-spinning");
    buttonEl.disabled = true;
    buttonEl.setAttribute("aria-busy", "true");

    const startedAt = performance.now();
    try {
      return await asyncFn();
    } finally {
      const elapsed = performance.now() - startedAt;
      if (!reduced && buttonEl.isConnected) {
        // Complete at least 1 full 640ms circle and finish cleanly at 0deg.
        const target = Math.max(SPINNER_CYCLE_MS, Math.ceil(elapsed / SPINNER_CYCLE_MS) * SPINNER_CYCLE_MS);
        const remaining = target - elapsed;
        if (remaining > 8) {
          await sleep(remaining);
        }
      }
      buttonEl.classList.remove("is-spinning");
      buttonEl.disabled = false;
      buttonEl.removeAttribute("aria-busy");
      buttonEl.style.minWidth = prevMinWidth;
      if (injectedSpinner && injectedSpinner.parentNode) {
        injectedSpinner.remove();
      }
    }
  }

  /* -----------------------------------------------------------------------
   * 4. Delayed Standalone Loader & Dual-Theme Skeleton System
   *    - Never appears before 300ms
   *    - Once visible, stays at least 500ms
   *    - Never covers already-rendered data during background polling
   * ----------------------------------------------------------------------- */
  function skeletonHtml(kind = "cards", count = 3) {
    const n = Math.max(1, Math.min(8, Number(count) || 3));
    if (kind === "bots") {
      return `<div class="fow-skel-group" data-skeleton="bots" aria-busy="true" aria-label="正在加载 Bot 列表">
        <div class="fow-skel-metrics">${Array.from({ length: 4 }, () => '<div class="fow-skel-box is-metric"></div>').join("")}</div>
        <div class="fow-skel-list">${Array.from(
          { length: n },
          () => `<div class="fow-skel-bot-row">
            <div class="fow-skel-avatar"></div>
            <div class="fow-skel-lines">
              <div class="fow-skel-line" style="width:42%"></div>
              <div class="fow-skel-line" style="width:78%"></div>
              <div class="fow-skel-line" style="width:55%"></div>
            </div>
          </div>`,
        ).join("")}</div>
      </div>`;
    }
    if (kind === "table" || kind === "artifacts") {
      return `<div class="fow-skel-group" data-skeleton="${escHtml(kind)}" aria-busy="true" aria-label="正在加载数据">
        ${Array.from(
          { length: n },
          () => `<div class="fow-skel-table-row">
            <div class="fow-skel-line" style="width:26%"></div>
            <div class="fow-skel-line" style="width:44%"></div>
            <div class="fow-skel-line" style="width:18%"></div>
          </div>`,
        ).join("")}
      </div>`;
    }
    return `<div class="fow-skel-group" data-skeleton="cards" aria-busy="true" aria-label="正在加载">
      <div class="fow-skel-grid">${Array.from({ length: n }, () => '<div class="fow-skel-box is-card"></div>').join("")}</div>
    </div>`;
  }

  function createDelayedLoader(onShow, onHide, opts = {}) {
    const delayMs = Number.isFinite(opts.delayMs) ? opts.delayMs : LOADER_DELAY_MS;
    const minStayMs = Number.isFinite(opts.minStayMs) ? opts.minStayMs : LOADER_MIN_STAY_MS;
    let shownAt = null;
    let cancelled = false;
    const timer = setTimeout(() => {
      if (cancelled) return;
      shownAt = performance.now();
      if (typeof onShow === "function") onShow();
    }, delayMs);

    return {
      isVisible: () => shownAt !== null,
      async finish() {
        cancelled = true;
        clearTimeout(timer);
        if (shownAt !== null) {
          const stayElapsed = performance.now() - shownAt;
          if (!prefersReducedMotion() && stayElapsed < minStayMs) {
            await sleep(minStayMs - stayElapsed);
          }
          if (typeof onHide === "function") onHide();
          return true;
        }
        return false;
      },
    };
  }

  function revealStaggered(root, selector) {
    if (!root || prefersReducedMotion()) return;
    const rows = [...root.querySelectorAll(selector)];
    rows.slice(0, 18).forEach((row, idx) => {
      row.classList.add("fow-stagger-row");
      row.style.setProperty("--stagger-delay", `${idx * STAGGER_STEP_MS}ms`);
    });
  }

  async function runWithSkeleton({
    container,
    kind = "cards",
    count = 3,
    hasExistingData = false,
    isBackgroundPoll = false,
    load,
    renderReal,
    revealSelector = null,
    delayMs = LOADER_DELAY_MS,
    minStayMs = LOADER_MIN_STAY_MS,
  }) {
    // Strictly never replace rendered content with a skeleton on background polls.
    if (hasExistingData || isBackgroundPoll || !container) {
      const result = await load();
      if (typeof renderReal === "function") renderReal(result);
      return { result, showedSkeleton: false };
    }
    const loader = createDelayedLoader(
      () => {
        if (container && container.isConnected) {
          container.innerHTML = `<section class="page">${skeletonHtml(kind, count)}</section>`;
        }
      },
      null,
      { delayMs, minStayMs },
    );
    try {
      const result = await load();
      const showed = await loader.finish();
      if (typeof renderReal === "function") renderReal(result);
      if (showed && revealSelector && container) {
        revealStaggered(container, revealSelector);
      }
      return { result, showedSkeleton: showed };
    } catch (err) {
      await loader.finish();
      throw err;
    }
  }

  /* -----------------------------------------------------------------------
   * 5. Progress Component (Determinate + Indeterminate, NO fabricated ETA)
   * ----------------------------------------------------------------------- */
  function formatElapsed(ms) {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const min = Math.floor(totalSec / 60);
    const sec = totalSec % 60;
    return `${String(min).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
  }

  const PROGRESS_STATE_META = {
    accepted: { label: "已受理", symbol: "◎", cls: "is-accepted" },
    running: { label: "进行中", symbol: "↻", cls: "is-running" },
    completed: { label: "已完成", symbol: "✓", cls: "is-completed" },
    failed: { label: "未完成", symbol: "✕", cls: "is-failed" },
  };

  function renderProgressCard(opts = {}) {
    const mode = opts.mode === "determinate" && Number.isFinite(opts.total) && opts.total > 0
      ? "determinate"
      : "indeterminate";
    const stateKey = PROGRESS_STATE_META[opts.state] ? opts.state : "running";
    const stateMeta = PROGRESS_STATE_META[stateKey];
    const title = opts.title || "执行进度";
    const phase = opts.phase || "";

    if (mode === "determinate") {
      const total = Math.max(1, Number(opts.total));
      const done = Math.max(0, Math.min(total, Number(opts.done || 0)));
      const pct = Math.round((done / total) * 100);
      return `<section class="fow-progress-card is-determinate ${stateMeta.cls}" data-progress-mode="determinate" data-progress-state="${escHtml(stateKey)}" aria-label="${escHtml(title)}">
        <div class="fow-progress-head">
          <div class="fow-progress-title">
            <strong>${escHtml(title)}</strong>
            <span class="fow-progress-badge ${stateMeta.cls}"><span aria-hidden="true">${stateMeta.symbol}</span>${escHtml(stateMeta.label)}</span>
          </div>
          <span class="fow-progress-ratio"><b>${done}</b> / ${total}（${pct}%）</span>
        </div>
        ${phase ? `<p class="fow-progress-phase">${escHtml(phase)}</p>` : ""}
        <div class="fow-progress-track" role="progressbar" aria-valuenow="${done}" aria-valuemin="0" aria-valuemax="${total}" aria-label="${escHtml(phase || title)}">
          <div class="fow-progress-fill" style="width:${pct}%"></div>
        </div>
      </section>`;
    }

    const startedAt = Number.isFinite(opts.startedAt) ? opts.startedAt : Date.now();
    const elapsedText = formatElapsed(Date.now() - startedAt);
    const steps = Array.isArray(opts.steps) ? opts.steps : [];
    const stepSymbol = { done: "✓", active: "●", pending: "○", error: "✕" };

    return `<section class="fow-progress-card is-indeterminate ${stateMeta.cls}" data-progress-mode="indeterminate" data-progress-state="${escHtml(stateKey)}" data-started-at="${startedAt}" aria-label="${escHtml(title)}">
      <div class="fow-progress-head">
        <div class="fow-progress-title">
          <strong>${escHtml(title)}</strong>
          <span class="fow-progress-badge ${stateMeta.cls}"><span aria-hidden="true">${stateMeta.symbol}</span>${escHtml(stateMeta.label)}</span>
        </div>
        <span class="fow-progress-elapsed" data-progress-elapsed>已用时 ${escHtml(elapsedText)}</span>
      </div>
      ${phase ? `<p class="fow-progress-phase">${escHtml(phase)}</p>` : ""}
      ${
        steps.length
          ? `<ol class="fow-progress-steps">${steps
              .map((st) => {
                const sState = st.state || "pending";
                return `<li class="is-${escHtml(sState)}"><span class="fow-step-sym" aria-hidden="true">${stepSymbol[sState] || "○"}</span><span>${escHtml(st.label || "")}</span></li>`;
              })
              .join("")}</ol>`
          : ""
      }
    </section>`;
  }

  function mountProgressTimers(root = document) {
    const updateAll = () => {
      const nodes = root.querySelectorAll('.fow-progress-card[data-progress-mode="indeterminate"]');
      nodes.forEach((card) => {
        const state = card.dataset.progressState;
        if (state === "completed" || state === "failed") return;
        const startedAt = Number(card.dataset.startedAt);
        const el = card.querySelector("[data-progress-elapsed]");
        if (el && Number.isFinite(startedAt)) {
          el.textContent = `已用时 ${formatElapsed(Date.now() - startedAt)}`;
        }
      });
    };
    updateAll();
    if (!progressTicker) {
      progressTicker = setInterval(() => {
        const nodes = document.querySelectorAll('.fow-progress-card[data-progress-mode="indeterminate"]');
        if (!nodes.length) {
          clearInterval(progressTicker);
          progressTicker = null;
          return;
        }
        nodes.forEach((card) => {
          const state = card.dataset.progressState;
          if (state === "completed" || state === "failed") return;
          const startedAt = Number(card.dataset.startedAt);
          const el = card.querySelector("[data-progress-elapsed]");
          if (el && Number.isFinite(startedAt)) {
            el.textContent = `已用时 ${formatElapsed(Date.now() - startedAt)}`;
          }
        });
      }, 1000);
    }
  }

  /* -----------------------------------------------------------------------
   * 6. Optimistic Helper — STRICTLY for low-risk pure-local UI actions ONLY
   *    (theme toggle, section collapse/expand, local filter/sort, draft toggles)
   *    NEVER use for invite, publish Bot version, approval gates, SkyPilot/TPU,
   *    or server/TLS config save.
   * ----------------------------------------------------------------------- */
  async function runOptimistic({ apply, commit, rollback, errorTitle = "本地操作未能保存", retryLabel = "重试" }) {
    let snapshot;
    if (typeof apply === "function") {
      snapshot = apply();
    }
    try {
      if (typeof commit === "function") {
        return await commit();
      }
      return undefined;
    } catch (err) {
      if (typeof rollback === "function") {
        try {
          rollback(snapshot);
        } catch (_) {}
      }
      toastError(err, {
        title: errorTitle,
        retryLabel,
        onRetry: () => runOptimistic({ apply, commit, rollback, errorTitle, retryLabel }),
      });
      return undefined;
    }
  }

  window.fowFeedback = {
    SPINNER_CYCLE_MS,
    LOADER_DELAY_MS,
    LOADER_MIN_STAY_MS,
    STAGGER_STEP_MS,
    prefersReducedMotion,
    classifyError,
    formatErrorHtml,
    toast,
    toastError,
    dismissToast,
    dismissByKey,
    withButtonSpinner,
    createDelayedLoader,
    skeletonHtml,
    runWithSkeleton,
    revealStaggered,
    renderProgressCard,
    mountProgressTimers,
    runOptimistic,
  };
})();
