// All measurements come from the work ledger or a separately labelled XPlane replay.
const FLEX = "flex-packed16-v6e";
const isFlex = (w) => w?.contract?.execution_profile_id === FLEX;
const stages = { initial: "首轮探索", feedback: "后续调优" };
const count = (n) => (Number.isInteger(n) ? n.toLocaleString("en-US") : "—");
const duration = (n) =>
  !Number.isFinite(n)
    ? "—"
    : n < 1000
      ? `${fmt(n, 1)} ms`
      : n < 60000
        ? `${fmt(n / 1000, 2)} s`
        : `${Math.floor(n / 60000)} 分 ${Math.floor(n / 1000) % 60} 秒`;
const ratio = (x) => (Number.isFinite(x) ? `${fmt(x, 5)}×` : "—");
const stats = (items) =>
  `<dl class="metrics">${items
    .map(
      ([k, v, caption, ic]) =>
        `<div><dt>${ic ? icon(ic) : ""}${k}</dt><dd>${v}</dd><small>${caption}</small></div>`,
    )
    .join("")}</dl>`;

const skyDiagnosis = (result) => {
  const data = result || {},
    server = data.server || {},
    advice =
      (data.advice || []).map((line) => `<li>${esc(line)}</li>`).join("") ||
      "<li>请检查 SkyPilot 配置后重试。</li>";
  return modal(
    data.reachable ? "SkyPilot 连接正常" : "SkyPilot 连接诊断",
    `<dl class="facts"><dt>客户端</dt><dd>${esc(data.client?.version || "未知")}</dd><dt>服务端</dt><dd>${esc(server.status || server.error || "未知")}</dd><dt>共享池</dt><dd>${esc(data.pool || "未知")} · ${esc(data.pool_status || "未知")}</dd></dl><ul class="sub">${advice}</ul>`,
    btn("close", "关闭"),
  );
};
window.skyDiagnosis = skyDiagnosis;

function effortValues(source, model) {
  const byModel = source?.effortsByModel || {};
  return Array.isArray(byModel[model])
    ? byModel[model]
    : Array.isArray(source?.efforts)
      ? source.efforts
      : [];
}

function effortOptions(source, model) {
  const values = effortValues(source, model);
  if (!values.length) {
    return '<option value="">当前模型未声明思考强度</option>';
  }
  return `<option value="">默认</option>${values.map((value) => choiceOption(value, value)).join("")}`;
}

function routePicker(key, title) {
  return `<fieldset class="route-picker"><legend>${title}</legend><label>Agent / 来源<select name="${key}"><option value="">内置策略 · 不调用模型</option>${ui.providers.map((p, i) => (p.models.length ? choiceOption(String(i), p.label) : "")).join("")}</select></label><label class="route-model">模型<select disabled name="${key}-model"><option>未选择来源</option></select></label><label>思考强度<select disabled name="${key}-effort"><option value="">当前模型未声明思考强度</option></select></label><small class="hint" style="grid-column:1/-1;margin-top:2px">仅使用本机来源与个人 API Key，按服务商实际用量计费；本机绑定不会写入共享 Bot 版本。</small></fieldset>`;
}

function routeFields(el, route) {
  const key = el.name,
    p = el.value === "" ? null : ui.providers[Number(el.value)],
    model = $(`[name="${key}-model"]`),
    effort = $(`[name="${key}-effort"]`);
  model.disabled = !p;
  model.innerHTML = p
    ? p.models.map((m) => choiceOption(m, m, route?.model)).join("")
    : '<option value="">未选择来源</option>';
  function refreshEffort() {
    const values = p && model.value ? effortValues(p, model.value) : [];
    effort.innerHTML = values.length
      ? effortOptions(p, model.value)
      : '<option value="">当前模型未声明思考强度</option>';
    effort.disabled = !values.length;
  }
  refreshEffort();
  if (route?.effort && p && !effort.disabled) effort.value = route.effort;
  model.oninput = refreshEffort;
  el.oninput = () => routeFields(el);
}

function routeValue(key) {
  const value = $(`[name="${key}"]`).value;
  if (!value) return null;
  const p = ui.providers[Number(value)],
    model = $(`[name="${key}-model"]`).value;
  if (!p?.models.includes(model)) throw Error("请重新选择来源和模型。");
  const effort = $(`[name="${key}-effort"]`)?.value || "";
  return effort ? { id: p.id, model, effort } : { id: p.id, model };
}

function usagePanel(w) {
  const calls = ev(w, "model_call"),
    routes = w.contract.budget.models || {};
  const total = (k) =>
    calls.every((c) => Number.isInteger(c.usage?.[k]))
      ? calls.reduce((a, c) => a + c.usage[k], 0)
      : null;
  const seconds = calls.reduce((a, c) => a + (Number.isFinite(c.elapsedMs) ? c.elapsedMs : 0), 0);
  const steps = w.steps || [];
  const remote = ev(w, "dispatch").filter((d) => ["done", "failed"].includes(d.state));
  const elapsed = remote.every((d) => cloudTime(d.remote) != null)
    ? remote.reduce((sum, d) => sum + cloudTime(d.remote), 0)
    : null;
  const end = w.evidence.findLast((e) =>
    [
      "measurement",
      "verification",
      "interrupted",
      "failure",
      "model_call",
      "dispatch",
      "baseline",
    ].includes(e.kind),
  );
  const wall = end ? Date.parse(end.created_at) - Date.parse(w.created_at) : null;
  const active = steps.reduce((s, i) => s + i.elapsed_ms, 0);
  return `${stats([
    [
      isFlex(w) ? "远端作业耗时" : "本机执行耗时",
      isFlex(w)
        ? remote.length
          ? duration(elapsed)
          : "—"
        : steps.length
          ? duration(active)
          : "—",
      isFlex(w) ? "不含排队 · 含编译与校验" : "不含模型等待及暂停",
      "clock",
    ],
    ["模型耗时", duration(seconds), `${calls.length} 次请求`, "bolt"],
    ["输入 Token", count(total("input")), `其中缓存 ${count(total("cached"))}`, "layers"],
    ["输出 Token", count(total("output")), "按服务端 usage 统计", "sparkles"],
  ])}
 <div class="route-line"><span>${icon("clock")} 创建至最近执行（含等待） <b>${duration(wall)}</b></span>${Object.entries(
   stages,
 )
   .map(
     ([k, label]) =>
       `<span>${stageIcon(k)} ${label} <b>${routes[k] ? esc(routes[k].model) : "内置策略"}</b></span>`,
   )
   .join("")}</div>
 ${
   calls.length
     ? `<div class="table-scroll"><table class="measurements"><thead><tr><th>轮次</th><th>模型 / 来源</th><th>输入</th><th>缓存</th><th>输出</th><th>耗时</th><th>状态</th></tr></thead><tbody>${calls
         .map(
           (c) =>
             `<tr><td>R${c.round}</td><td>${esc(c.model)}<small>${esc(c.provider)}</small></td><td>${count(c.usage?.input)}</td><td>${count(c.usage?.cached)}</td><td>${count(c.usage?.output)}</td><td>${duration(c.elapsedMs)}</td><td class="${c.status === "ok" ? "good" : "bad"}">${c.status === "ok" ? "成功" : "失败"}</td></tr>`,
         )
         .join("")}</tbody></table></div>`
     : '<p class="sub">暂无自动模型调用。手动提案不计入 Token。</p>'
 }`;
}

function roofTable(pair, goalPct = 0) {
  const { base, trial: t } = pair;
  const hbmCount = t.rows.filter((r) => String(r.bound).toUpperCase().includes("HBM")).length;
  const mxuCount = t.rows.length - hbmCount;
  const hbmPct = t.rows.length ? (100 * hbmCount) / t.rows.length : 0;
  const mxuPct = 100 - hbmPct;
  const ge50 = t.rows.filter((r) => r.roofPct >= 50).length;
  const ge60 = t.rows.filter((r) => r.roofPct >= 60).length;

  return `${stats([
    ["Host 端到端", ms(t.hostMs), `基线 ${ms(base.hostMs)} · ${ratio(t.hostSpeedup)}`, "clock"],
    ["TPU 主核 P50", ms(t.kernelMs), `基线 ${ms(base.kernelMs)} · ${ratio(t.speedup)}`, "cpu"],
    ["硬件下界", ms(t.idealMs), "逐组取计算、带宽较大值", "layers"],
    [
      "Roofline 达成率",
      `${fmt(t.roofPct, 3)}%`,
      `基线 ${fmt(base.roofPct, 3)}% · 差 ${ms(t.kernelMs - t.idealMs)}`,
      "chart",
    ],
  ])}
 <div class="bottleneck-bar-card">
   <div class="spread">
     <strong>${icon("cpu")} 16 组分段瓶颈分布与 Roofline 达成</strong>
     <small>≥ 50%：<b>${ge50}</b> 组 · ≥ 60%：<b>${ge60}</b> 组${goalPct ? ` · 合同门槛 ≥ ${goalPct}%` : ""}</small>
   </div>
   <div class="bottleneck-track" aria-label="HBM 与 MXU 受限占比">
     <div class="bottleneck-hbm" style="width:${hbmPct.toFixed(1)}%" title="HBM 带宽受限 ${hbmCount} 组"></div>
     <div class="bottleneck-mxu" style="width:${mxuPct.toFixed(1)}%" title="MXU 计算受限 ${mxuCount} 组"></div>
   </div>
   <div class="bottleneck-legend">
     <span><i style="background:var(--ctp-sapphire)"></i>HBM 带宽受限 · ${hbmCount} 组</span>
     <span><i style="background:var(--ctp-mauve)"></i>MXU 计算受限 · ${mxuCount} 组</span>
     <span><i style="background:var(--brand)"></i>蓝条为当前达成率</span>
     <span><i style="background:var(--ink)"></i>竖线为 16 头基线</span>
     ${goalPct ? `<span><i style="background:var(--ctp-green)"></i>绿线为合同门槛 (${goalPct}%)</span>` : ""}
   </div>
 </div>
 <div class="table-scroll"><table class="measurements roof"><thead><tr><th>输入分段</th><th>Host / ms</th><th>TPU / ms</th><th>主核加速</th><th>下界 / ms</th><th>受限于</th><th>达成率</th><th><div class="roof-scale"><span>0%</span><span>50%</span><span>100%</span></div></th></tr></thead><tbody>${t.rows
   .map(
     (r, i) =>
       `<tr><td><code>${esc(r.name)}</code></td><td>${fmt(r.hostMs, 4)}</td><td>${fmt(r.kernelMs, 4)}</td><td class="${r.speedup >= 1 ? "good" : ""}">${ratio(r.speedup)}</td><td>${fmt(r.idealMs, 4)}</td><td><span class="meta-chip">${esc(r.bound)}</span></td><td><b>${fmt(r.roofPct, 2)}%</b></td><td><div class="bar" title="基线 ${fmt(base.rows[i].roofPct, 3)}%"><i style="width:${Math.min(r.roofPct, 100)}%"></i><em style="left:${Math.min(base.rows[i].roofPct, 100)}%"></em>${goalPct ? `<b class="goal-tick" style="left:${Math.min(goalPct, 100)}%"></b>` : ""}</div></td></tr>`,
   )
   .join("")}</tbody></table></div>
 <details class="help"><summary>${icon("file")} 计算方法与原件摘要</summary><p>单芯片 v6e · BF16 918 TFLOP/s · HBM 1,638 GB/s。有效 FLOPs 按段内因果三角形计；Q、K、V 各读一次，O 写一次。逐组取 max(计算时间, HBM 时间)，总达成率 = Σ下界 / Σ主核 P50。对齐控制组不参与。Host 包含同步等待，不能与 TPU 时间相加。</p><pre>${json([base, t].map(({ case: name, source, events, resultSha, traceSha }) => ({ name, source, events, resultSha, traceSha })))}</pre></details>`;
}

function cloudTime(r) {
  return Number.isFinite(r?.start_at) && Number.isFinite(r?.end_at) && r.end_at >= r.start_at
    ? 1000 * (r.end_at - r.start_at)
    : null;
}

function jobTable(w) {
  const jobs = ev(w, "dispatch").filter((d) => ["done", "failed"].includes(d.state));
  if (!jobs.length) return "";
  const minSpeedup = w.contract.invariants.minSpeedup || 1 / w.contract.target_ratio;
  const minRoof = w.contract.invariants.minRooflinePct || 0;
  return `<div class="table-title"><h2>${icon("diff")} 逐次作业对照</h2><small>合同双门槛：≥ ${fmt(minSpeedup, 3)}× · Roofline ≥ ${minRoof}%</small></div><div class="table-scroll"><table class="measurements"><thead><tr><th>作业</th><th>分组</th><th>执行耗时</th><th>Host / ms</th><th>Host 加速</th><th>主核 / ms</th><th>主核加速</th><th>下界 / ms</th><th>达成率</th></tr></thead><tbody>${jobs
    .map((d) => {
      const verify = d.request?.verify;
      const trial = w.trials.find((t) => t.candidate_id === d.request?.candidateId);
      const result = verify ? ev(w, "verification").find((v) => v.job === d.job) : trial?.result;
      const t = result?.pair?.trial;
      const passSpeed = t && t.speedup >= minSpeedup;
      const passRoof = t && t.roofPct >= minRoof;
      return `<tr><td>${verify ? "复测" : "试验"} #${esc(d.job)}<small>${esc(d.proposalSource)}</small></td><td>16 → ${d.request?.heads?.candidate ?? "—"} 头</td><td>${duration(cloudTime(d.remote))}</td>${t ? `<td>${fmt(t.hostMs)}</td><td>${ratio(t.hostSpeedup)}</td><td>${fmt(t.kernelMs)}</td><td class="${passSpeed ? "good" : ""}"><b>${ratio(t.speedup)}</b></td><td>${fmt(t.idealMs)}</td><td class="${passRoof ? "good" : ""}"><b>${fmt(t.roofPct, 2)}%</b></td>` : `<td colspan="6" class="bad">${esc(d.remote?.failure || d.remote?.status || "无结果")}</td>`}</tr>`;
    })
    .join("")}</tbody></table></div>`;
}

function tpuPanel(w) {
  const latest = ev(w, "dispatch").at(-1),
    remote = latest?.remote,
    status =
      latest?.state === "unknown"
        ? "提交结果待核对"
        : latest?.state === "queued"
          ? remote?.status || "已提交，等待同步"
          : latest?.state === "prepared"
            ? "作业包已准备"
            : latest?.state === "done"
              ? "作业完成"
              : latest?.state === "failed"
                ? "作业失败"
                : "未提交";
  const pillClass =
    latest?.state === "done"
      ? "archived"
      : latest?.state === "failed"
        ? "no_winner"
        : latest?.state === "queued"
          ? "running"
          : latest?.state === "prepared" || latest?.state === "unknown"
            ? "waiting_approval"
            : "draft";
  const goalPct = w.contract?.invariants?.minRooflinePct || 0;
  return `<section class="monitor-pool-card">
    <div>
      <div class="title">
        <h2>${icon("monitor")} 当前任务 · TPU 共享池监控</h2>
        <span class="status ${pillClass}">${esc(status)}</span>
      </div>
      <div id="sky-state" class="monitor-pool-meta">
        <span>${icon("cpu")} shared-v6e · 单芯片 v6e-1</span>
        <span>${icon("git")} ${esc(latest?.name || "尚未生成作业包")}</span>
        ${latest?.job ? `<span>${icon("layers")} Job #${esc(latest.job)}</span>` : ""}
        ${latest?.request?.heads?.candidate != null ? `<span>${icon("sliders")} 16 → ${latest.request.heads.candidate} 头</span>` : ""}
      </div>
    </div>
    <div class="actions">
      ${btn("check-sky", "检查连接", "refresh")}
    </div>
  </section>
  ${jobTable(w)}
  <section class="replay-banner">
    <div>
      <div class="title">
        <h2>${icon("chart")} 历史回放 · Job 1726</h2>
        <span class="meta-chip">仅复算历史 XPlane · 不计入本任务成绩</span>
      </div>
      <p class="sub" style="margin:4px 0 0">用于核对单芯片 v6e 硬件下界与 16 组分段计分口径。</p>
    </div>
    <div>${ui.flex.history ? btn("replay", "读取原件", "file") : '<span class="meta-chip">未找到本机历史文件</span>'}</div>
  </section>
  ${ui.replay ? roofTable(ui.replay, goalPct) : ""}`;
}

// Observe only an existing job. A timer must never launch a job or trigger a model call.
let observing = false;
setInterval(async () => {
  const w = current();
  if (
    observing ||
    ui.busy ||
    dialog.open ||
    document.hidden ||
    ui.view !== "detail" ||
    !isFlex(w) ||
    ev(w, "dispatch").at(-1)?.state !== "queued"
  )
    return;
  observing = true;
  try {
    const updated = await api(`/works/${w.work_id}/sync`, { version: w.version });
    if (
      current()?.work_id === w.work_id &&
      current().version === w.version &&
      !ui.busy &&
      !dialog.open
    ) {
      if (updated.version !== w.version) {
        ui.works = ui.works.map((x) => (x.work_id === w.work_id ? updated : x));
        ui.selected = null;
        render();
      }
      const watch = $("#watch");
      if (watch) watch.textContent = `上次同步 ${time(Date.now())} · 每 30 秒查询一次`;
    }
  } catch (e) {
    if (current()?.work_id === w.work_id && $("#watch"))
      $("#watch").textContent = `同步未完成：${e.message}。可手动同步。`;
  } finally {
    observing = false;
  }
}, 30000);

function flexDetail(w) {
  const a = ev(w, "dispatch").at(-1),
    ready = a?.state === "prepared",
    unknown = a?.state === "unknown",
    queued = a?.state === "queued",
    verifying = w.status === "verifying";
  const identity = a?.remote
    ? `${a.remote.name || a.name || "未命名"} · ${a.remote.pool || "池未知"} · ${a.remote.id ? "Job " + a.remote.id : "编号待核对"}`
    : "尚未获得远端身份";
  const stage = w.search_generation ? "feedback" : "initial";
  const model = w.contract.budget.models?.[stage];
  const screening = ev(w, "lowering").findLast((r) => r.manifest === a?.manifest);
  const done = w.status === "exported",
    passed = w.status === "waiting_approval";
  const pairs = w.trials.map((t) => t.result?.pair);
  const validPairs = pairs.filter(Boolean);
  const bestPair = validPairs.reduce(
    (best, item) => (!best || item.trial.kernelMs < best.trial.kernelMs ? item : best),
    null,
  );
  const checks = ev(w, "verification");
  const selected = ui.selected ?? pairs.length - 1;
  const pair = checks.length && ui.selected == null ? checks.at(-1).pair : pairs[selected];
  const goalPct = w.contract?.invariants?.minRooflinePct || 0;
  const summary = graphSummary(w);
  const doneStages = summary.filter((s) => s.state === "done").length;
  const calls = ev(w, "model_call");
  const totalTok = calls.reduce(
    (acc, c) => acc + (Number.isInteger(c.usage?.input) ? c.usage.input : 0) + (Number.isInteger(c.usage?.output) ? c.usage.output : 0),
    0,
  );
  const next = done
    ? "已写入独立分支"
    : passed
      ? "复测通过"
      : w.status === "no_winner"
        ? "未达标"
        : unknown
          ? "提交待核对"
          : queued
            ? a.remote?.status || "已提交"
            : ready
              ? "等待提交"
              : verifying
                ? "等待换输入复测"
                : "准备候选";
  const action = passed
    ? btn("confirm-export", "确认写入实验分支", "fork", "primary")
    : done || w.status === "no_winner"
      ? ""
      : queued || unknown
        ? btn("observe", "同步作业", "refresh", "primary")
        : ready
          ? !(a.name || "").startsWith(ui.flex.jobPrefix)
            ? btn("repack", "更新作业名称", "refresh", "primary")
            : btn("confirm-sky", "提交 TPU 作业", "bolt", "primary")
          : btn("prepare", verifying ? "准备复测" : "准备试验", "fork", "primary");

  return `<section class="page">
    <div class="heading">
      <div>
        <div class="title"><h1>${esc(w.title)}</h1>${label(w)}</div>
        <p class="objective">${esc(w.objective)}</p>
      </div>
      <div class="actions"><span class="meta-chip">${esc(next)}</span>${action}</div>
    </div>
    ${renderHumanGateBar(w)}
    <div class="draft-strip">
      ${icon("git")}<code>${esc(w.contract.workload.baseBranch || "perf/flex")} → ${esc(w.contract.workload.branch)}</code>
      <span class="meta-chip">${icon("monitor")} ${esc(identity)}</span>
      <span>${targetLine(w.contract)} · ${w.trials.length}/${w.max_trials} 次</span>
    </div>
    ${stats([
      [
        "端到端 / TPU 主核",
        bestPair ? ms(bestPair.trial.kernelMs) : "—",
        bestPair
          ? `Host ${ms(bestPair.trial.hostMs)} · 基线 ${ms(bestPair.base.kernelMs)}`
          : w.contract.workload.staticRooflineMs
            ? `静态硬件下界 ${ms(w.contract.workload.staticRooflineMs)}`
            : "等待首次设备实测",
        "cpu",
      ],
      [
        "Roofline 达成率",
        bestPair ? `${fmt(bestPair.trial.roofPct, 2)}%` : "—",
        `${goalPct ? `合同门槛 ≥ ${goalPct}%` : "未设 Roofline 下限"} · 硬件下界 ${bestPair ? ms(bestPair.trial.idealMs) : "—"}`,
        "chart",
      ],
      [
        "与 Baseline 比值",
        bestPair && Number.isFinite(bestPair.trial.speedup) ? ratio(bestPair.trial.speedup) : "—",
        `目标 ≥ ${fmt(w.contract.invariants.minSpeedup || 1 / w.contract.target_ratio, 3)}× · ${doneStages}/${summary.length} Bot 完成`,
        "compare",
      ],
      [
        "模型与作业",
        `${w.trials.length} / ${w.max_trials} 轮`,
        `${calls.length} 次模型调用${totalTok ? ` · ${count(totalTok)} tok` : ""}`,
        "bolt",
      ],
    ])}
    ${
      ready
        ? `<div class="dispatch-line"><span>${held(w) ? '<b class="bad">共享池不可达 · 尚未提交</b>　' : ""}${icon("layers")} ${esc(a.proposalSource)} · 16 → ${a.request?.heads?.candidate ?? "—"} 头${
            screening
              ? ` · 离线 lowering ${screening.rows.filter((r) => r.ok).length}/${screening.rows.length}`
              : ""
          }</span>${!a.request?.verify ? btn("lower", "离线筛选", "cpu") : ""}</div>`
        : ""
    }
    ${unknown ? '<div class="dispatch-line"><label style="margin:0;flex:1">核对 SkyPilot 中同名作业的 ID<input type="number" id="job-id" min="1" style="margin:6px 0 0;max-width:260px"></label></div>' : ""}
    ${w.contract.budget.node ? `<p class="branchnote">${icon("stack")} 固化技能包 · <b>${esc(w.contract.budget.node.title)}</b>：${w.contract.budget.nodeStage === "feedback" ? "进入调整方案时，若尚未测试则优先复验" : "首轮固定复验"} ${w.contract.budget.node.heads} 头。复验该分组时不调用提案模型。</p>` : ""}
    ${a && !ready ? `<p class="sub" style="margin:8px 0 0">${icon("layers")} ${esc(a.name)} ${a.job ? "· Job " + a.job : ""} · 基线 16 头 / 候选 ${a.request?.heads?.candidate ?? "—"} 头</p>` : ""}
    ${queued ? '<p class="branchnote" id="watch" role="status">' + icon("clock") + ' 本页每 30 秒查询一次已提交的作业。切到其他页面会停止自动查询。</p>' : ""}
    ${a?.state === "failed" ? `<p class="warning">${icon("error")} 作业未完成：${esc(a.remote?.failure || a.remote?.status || "无结果")}。本次不计分。</p>` : ""}
    ${done ? `<p class="branchnote good">${icon("check")} 已写入 ${esc(ev(w, "branch_export").at(-1).path)}，未提交或合并。</p>` : ""}
    <nav class="tabs" role="tablist" aria-label="Flex 任务视图">${[
      ["trace", "Bot 拓扑与实验", "fork"],
      ["board", "Kernels 监控", "monitor"],
      ["artifacts", "产物与大圆桌", "artifact"],
      ["report", "复测报告", "shield"],
      ["events", "作业记录", "clock"],
      ["spec", "冻结合同", "json"],
    ]
      .map(
        ([id, title, ic]) =>
          `<button role="tab" aria-selected="${ui.tab === id}" class="${ui.tab === id ? "active" : ""}" data-tab="${id}">${icon(ic)}${title}</button>`,
      )
      .join("")}</nav>
    ${
      ui.tab === "spec"
        ? `<section class="document"><div class="spread"><h2>${icon("json")} 冻结合同</h2><code>${esc(w.contract_digest)}</code></div><pre style="margin-top:12px">${json(w.contract)}</pre></section>`
        : ui.tab === "events"
          ? events(w, [])
          : ui.tab === "artifacts"
            ? renderRoundtablePanel(w) + renderArtifactsBrowser(w)
            : ui.tab === "board"
              ? tpuPanel(w) + renderOptimizationSummaryCard(w, bestPair) + renderArtifactsBrowser(w, true)
              : ui.tab === "report"
                ? (checks.length
                    ? roofTable(checks.at(-1).pair, goalPct)
                    : '<div class="await"><h2>尚未获得独立复测结果</h2><p>预算用完且出现达标候选后，可换用独立输入提交复测作业。</p></div>') +
                  assetLinks(w)
                : (!ready &&
                  !unknown &&
                  !queued &&
                  !passed &&
                  !done &&
                  !verifying &&
                  w.status !== "no_winner" &&
                  !(
                    w.contract.budget.node &&
                    (w.contract.budget.nodeStage || "initial") === stage &&
                    !w.candidates.some((c) => c.payload.config.heads === w.contract.budget.node.heads)
                  )
                    ? `<div class="dispatch-line"><label class="heads" style="margin:0;display:flex;align-items:center;gap:10px;flex-wrap:wrap"><span>${icon("sliders")} 本轮头分组</span><select id="heads" style="margin:0;width:auto;min-width:260px"><option value="">${esc(model ? stages[stage] + " · " + model.model : "内置策略 · 不调用模型")}</option>${w.contract.workload.knobs.heads
                        .filter((h) => !w.candidates.some((c) => c.payload.config.heads === h))
                        .map((h) => `<option value="${h}">${h} 头</option>`)
                        .join("")}</select></label><small>留空将由当前 Bot 或内置策略决定</small></div>`
                    : "") +
                  graph(w) +
                  renderRoundtablePanel(w) +
                  renderOptimizationSummaryCard(w, bestPair) +
                  (w.contract.workload.staticRooflineMs
                    ? `<p class="sub">${icon("layers")} 静态硬件下界 ${ms(w.contract.workload.staticRooflineMs)} · 16 组 Σ max(计算时间, HBM 时间) · 仅 XPlane 主核实测参与评分</p>`
                    : "") +
                  flexTrend(w, pairs) +
                  `<div class="trial-picker">${w.trials
                    .map(
                      (t, i) =>
                        `<button class="${pair && pair === pairs[i] ? "active" : ""}" data-trial="${i}">${tag(i)}　${pairs[i] ? ratio(pairs[i].trial.speedup) + " · " + fmt(pairs[i].trial.roofPct, 2) + "%" : esc(t.failure_reason)}</button>`,
                    )
                    .join("")}${checks.length ? `<button class="${ui.selected == null ? "active" : ""}" data-trial="verify">${icon("shield")}换输入复测</button>` : ""}</div>` +
                  (pair
                    ? roofTable(pair, goalPct)
                    : '<div class="await"><h2>等待有效的设备测量</h2><p>固定 Packed16，B1 · H96 · S8192 · D128 · BF16。每组 20 次 Host、10 次 XPlane 主核计时。缺少设备记录不排名。</p></div>') +
                  renderArtifactsBrowser(w, true) +
                  usagePanel(w)
    }</section>`;
}

function renderOptimizationSummaryCard(w, bestPair = null) {
  const candidates = w.candidates || [];
  const headsTried = candidates
    .map((c) => c.payload?.config?.heads)
    .filter((h) => h != null);
  const decisions = ev(w, "search_decision");
  const summaryText = bestPair
    ? `固定 512×512 分块探索头分组 ${headsTried.length ? headsTried.join(" / ") : "16"}，最优主核 ${ms(bestPair.trial.kernelMs)}（相对 16 头基线 ${ratio(bestPair.trial.speedup)}，Roofline ${fmt(bestPair.trial.roofPct, 2)}%）。`
    : decisions.length
      ? decisions.at(-1).rationale || "按策略探索参数空间并记录每轮收益归因。"
      : "尚未完成首轮设备实测；实测后自动归因每轮参数与调度收益。";
  return `<section class="opt-summary-card" aria-label="缩略版优化思路">
    <div class="spread">
      <h3>${icon("sparkles")} 缩略版优化思路与收益归因</h3>
      <span class="meta-chip">${candidates.length} 组候选 · ${w.trials.length} 次测量</span>
    </div>
    <p>${esc(summaryText)}</p>
  </section>`;
}

async function loadMonitorData() {
  const [cmp] = await Promise.all([
    api("/runs/compare"),
    typeof loadBotsData === "function" ? loadBotsData().catch(() => {}) : Promise.resolve(),
  ]);
  ui.compareData = cmp;
  ui.monitorLoaded = true;
  const runs = ui.compareData?.runs || [];
  if (!ui.monitorRunId && runs.length) {
    ui.monitorRunId = runs[0].work_id;
  }
  if (ui.monitorRunId) {
    const live = typeof ensureRunLiveState === "function" ? ensureRunLiveState(ui.monitorRunId) : null;
    if (live) live.artifactsError = null;
    await fetchRunArtifacts(ui.monitorRunId, true).catch((err) => {
      if (live) live.artifactsError = err;
    });
    const teamId = resolveArtifactsTeamId(live?.artifacts);
    if (teamId) {
      await loadArtifactRetentionPreview(teamId).catch(() => {});
    }
  }
}

function formatArtifactBytes(bytes) {
  if (!Number.isFinite(Number(bytes))) return null;
  const n = Number(bytes);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function formatRetentionDuration(seconds) {
  if (!Number.isFinite(Number(seconds)) || Number(seconds) < 0) return null;
  const s = Number(seconds);
  if (s >= 86400) return `${Math.round(s / 86400)} 天`;
  if (s >= 3600) return `${Math.round(s / 3600)} 小时`;
  return `${Math.round(s)} 秒`;
}

const ACTIVE_MIME_TYPES = new Set([
  "text/html",
  "application/xhtml+xml",
  "image/svg+xml",
  "text/xml",
  "application/xml",
  "text/javascript",
  "application/javascript",
  "application/ecmascript",
  "application/x-javascript",
  "text/ecmascript",
  "application/x-shockwave-flash",
]);

function isActiveArtifactContentType(contentType, filename = "") {
  const mime = String(contentType || "")
    .split(";")[0]
    .trim()
    .toLowerCase();
  if (mime) {
    if (ACTIVE_MIME_TYPES.has(mime)) return true;
    if (mime.endsWith("+xml") || mime.endsWith("+html")) return true;
    if (mime.includes("html") || mime.includes("svg") || mime.includes("javascript")) return true;
  }
  const name = String(filename || "").trim().toLowerCase();
  if (/\.(?:html?|xhtml|svgz?|xml|m?js|cjs)$/.test(name)) return true;
  return false;
}
window.isActiveArtifactContentType = isActiveArtifactContentType;

function decodeArtifactBase64(b64) {
  if (typeof b64 !== "string") {
    throw Object.assign(new Error("服务端未返回有效的 contentBase64 载荷。"), {
      source: "local_service",
    });
  }
  const cleaned = b64.replace(/\s+/g, "");
  if (cleaned.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(cleaned)) {
    throw Object.assign(new Error("产物 Base64 内容格式无效，已中止下载。"), {
      source: "local_service",
    });
  }
  let binary;
  try {
    binary = atob(cleaned);
  } catch (_) {
    throw Object.assign(new Error("产物 Base64 解码失败，已中止下载。"), {
      source: "local_service",
    });
  }
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

function sanitizeDownloadFilename(rawName, fallbackId) {
  const base = String(rawName || "").replace(/^.*[\\/]/, "").replace(/[\x00-\x1f<>:"|?*]/g, "_").trim();
  return base || `${String(fallbackId || "artifact").replace(/[^a-zA-Z0-9._-]/g, "_")}.bin`;
}

/**
 * Authenticated artifact content download helper (exported on window for Orchestration reuse).
 * Signature: window.downloadRunArtifact(runId, artifactId, meta?)
 *   -> Promise<{ ok: boolean, filename?: string, size?: number, sha256?: string|null, contentType?: string, error?: Error }>
 * Strictly non-optimistic: awaits 200 OK from GET /api/v2/runs/{runId}/artifacts/{artifactId}/content,
 * validates & decodes contentBase64 into Uint8Array/Blob, forces application/octet-stream for active
 * content (HTML/SVG/XML/JS), and NEVER shows "已下载" or triggers download on any error.
 */
async function downloadRunArtifact(runId, artifactId, meta = {}) {
  if (!runId || !artifactId) {
    const err = Object.assign(new Error("缺少任务 Run ID 或产物 ID，无法下载。"), { source: "task" });
    window.fowFeedback?.toastError?.(err, { title: "产物下载失败" });
    return { ok: false, error: err };
  }
  const path = `/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifactId)}/content`;
  let res;
  try {
    res = await api(path);
  } catch (err) {
    window.fowFeedback?.toastError?.(err, {
      title: "产物下载失败",
      path,
      teamContext: Boolean(ui.team),
    });
    return { ok: false, error: err };
  }

  let bytes;
  try {
    bytes = decodeArtifactBase64(res?.contentBase64);
  } catch (err) {
    window.fowFeedback?.toastError?.(err, { title: "产物下载失败", path });
    return { ok: false, error: err };
  }

  const filename = sanitizeDownloadFilename(res?.filename || res?.name || meta?.name, artifactId);
  const rawMime = String(res?.contentType || meta?.contentType || "application/octet-stream").trim();
  const isActive = isActiveArtifactContentType(rawMime, filename);
  const blobType = isActive ? "application/octet-stream" : rawMime || "application/octet-stream";

  const blob = new Blob([bytes], { type: blobType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener noreferrer";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 3000);

  const sizeLabel = formatArtifactBytes(bytes.byteLength);
  window.fowFeedback?.toast?.({
    variant: "ok",
    message: `已下载产物「${filename}」${sizeLabel ? `（${sizeLabel}）` : ""}${isActive ? " · 主动内容已按附件下载" : ""}`,
  });
  return {
    ok: true,
    filename,
    size: bytes.byteLength,
    sha256: res?.sha256 || meta?.sha256 || null,
    contentType: rawMime,
  };
}
window.downloadRunArtifact = downloadRunArtifact;

function resolveArtifactsTeamId(items) {
  if (ui.devMode || !ui.team) return null;
  const fromPrincipal = ui.team?.principal?.teamId || null;
  if (fromPrincipal) return fromPrincipal;
  if (Array.isArray(items)) {
    const teamItem = items.find((a) => {
      const sc = String(a?.scope || "").trim().toLowerCase();
      return Boolean(a?.teamId) && (sc === "team" || sc === "shared" || sc === "team-shared");
    });
    if (teamItem?.teamId) return teamItem.teamId;
  }
  return null;
}

async function loadArtifactRetentionPreview(teamId) {
  if (!teamId) return null;
  ui.retentionPreviewByTeam = ui.retentionPreviewByTeam || {};
  try {
    const data = await api(`/teams/${encodeURIComponent(teamId)}/artifacts/retention-preview`);
    if (data && typeof data === "object") {
      ui.retentionPreviewByTeam[teamId] = { ok: true, data };
      return data;
    }
    ui.retentionPreviewByTeam[teamId] = { ok: false, hidden: true };
    return null;
  } catch (_) {
    // Gracefully omit/hide when local mode, 404, disabled, or unauthorized — never fabricate counts.
    ui.retentionPreviewByTeam[teamId] = { ok: false, hidden: true };
    return null;
  }
}
window.loadArtifactRetentionPreview = loadArtifactRetentionPreview;

function renderRetentionPreviewHtml(teamId) {
  if (!teamId) return "";
  const entry = ui.retentionPreviewByTeam?.[teamId];
  if (!entry || !entry.ok || !entry.data) return "";
  const d = entry.data;
  const candidates = Array.isArray(d.candidates) ? d.candidates : [];
  const usedText = formatArtifactBytes(d.usedBytes);
  const quotaText = formatArtifactBytes(d.quotaBytes);
  const remainText = formatArtifactBytes(d.remainingBytes);
  const reclaimText = formatArtifactBytes(d.wouldReclaimBytes);
  const retentionText = formatRetentionDuration(d.retentionSeconds);

  const summaryBits = [
    usedText && quotaText ? `已用 ${usedText} / 配额 ${quotaText}` : usedText ? `已用 ${usedText}` : null,
    remainText ? `剩余 ${remainText}` : null,
    retentionText ? `保留窗口 ${retentionText}` : null,
    `超期候选 ${candidates.length} 项`,
    reclaimText ? `预计可回收 ${reclaimText}` : null,
  ].filter(Boolean);

  return `<section class="art-retention-card" data-retention-preview="${esc(teamId)}" aria-label="团队产物保留只读预览">
    <div class="spread">
      <strong>${icon("clock")} 团队产物保留预览（${esc(teamId)}）</strong>
      <span class="meta-chip">只读预览 · 不执行删除</span>
    </div>
    <div class="art-index-meta">${summaryBits.map((b) => `<span>${esc(b)}</span>`).join("")}</div>
    ${
      candidates.length
        ? `<details class="art-retention-details">
            <summary>查看 ${candidates.length} 项超期候选明细（只读）</summary>
            <div class="art-retention-list">
              ${candidates
                .slice(0, 20)
                .map(
                  (c) => `<div class="art-retention-row">
                    <code>${esc(c.artifactId || "—")}</code>
                    <span>Run: ${esc(c.runId || "—")}</span>
                    <span>${esc(formatArtifactBytes(c.size) || "—")}</span>
                    <span class="meta-chip">${c.reclaimable ? "可回收" : "仍被引用"}</span>
                  </div>`,
                )
                .join("")}
            </div>
          </details>`
        : ""
    }
  </section>`;
}

function renderMonitorArtifactsIndex(w, selectedRun = null) {
  if (!w || w.teamRecord) return "";
  const live = typeof ensureRunLiveState === "function" ? ensureRunLiveState(w.work_id) : null;
  const items = live?.artifacts || null;
  const err = live?.artifactsError || null;
  const selectedId = live?.selectedArtifactId || null;
  const activeDetail = live?.artifactDetail || null;
  const firstArt = Array.isArray(items) && items.length ? items[0] : null;

  // Build real hierarchy strictly from available fields (never fabricate missing levels)
  const hierLevels = [];
  const teamLabel =
    firstArt?.teamId ||
    ui.team?.principal?.teamId ||
    ui.team?.principal?.team ||
    (ui.devMode ? "开发工作区" : "本地工作区");
  if (teamLabel) hierLevels.push(["团队", teamLabel]);
  const projectLabel =
    firstArt?.projectId ||
    w.projectId ||
    w.contract?.workload?.projectId ||
    w.contract?.workload?.repo ||
    selectedRun?.kernel ||
    null;
  if (projectLabel) hierLevels.push(["项目", projectLabel]);
  const taskLabel = w.title || firstArt?.taskId || null;
  if (taskLabel) hierLevels.push(["任务", taskLabel]);
  const runLabel = firstArt?.runId || selectedRun?.work_id || w.work_id || null;
  if (runLabel) hierLevels.push(["Run", runLabel]);
  if (firstArt?.caseId) hierLevels.push(["case", firstArt.caseId]);
  if (firstArt?.attemptId) hierLevels.push(["尝试", firstArt.attemptId]);

  const SYNTHETIC_IDS = new Set(["summary-json", "contract-json", "run-log"]);

  let listContent = "";
  if (err) {
    listContent =
      window.fowFeedback?.formatErrorHtml(err, {
        retryAction: "refresh-artifacts",
        retryAttrs: `data-work-id="${esc(w.work_id)}"`,
      }) || `<p class="warning">${esc(err.message || "无法读取产物索引")}</p>`;
  } else if (!items) {
    listContent = live?.loadingArtifacts
      ? (window.fowFeedback?.skeletonHtml("artifacts", 3) || '<div class="event-empty">正在索引本任务产物…</div>')
      : '<div class="event-empty">点击「刷新索引」加载本任务已授权的产物索引。</div>';
  } else if (!items.length) {
    listContent = `<div class="await" data-artifacts-empty><h3>当前任务尚无产物索引</h3><p>完成基线、候选测量或复测后，已授权的产物元数据会按层级在此展示。</p></div>`;
  } else {
    const rowsHtml = items
      .map((a) => {
        const aid = a.artifactId || a.artifact_id || "";
        const name = a.name || aid;
        const sizeText = formatArtifactBytes(a.size ?? a.size_bytes);
        const scopeRaw = String(a.scope || "").trim().toLowerCase();
        const isTeamScope = scopeRaw === "team" || scopeRaw === "shared" || scopeRaw === "team-shared";
        const isLocalOnly =
          scopeRaw === "local-only" ||
          scopeRaw === "local" ||
          scopeRaw === "private" ||
          a.downloadable === false ||
          !isTeamScope;
        const scopeLabel = isTeamScope ? "团队共享" : a.downloadable === false || scopeRaw === "local-only" ? "本地私有 · 不出机" : "本地私有";
        const isSynthetic = Boolean(a.synthetic === true || SYNTHETIC_IDS.has(aid));
        const digestText = a.sha256 || a.digest || null;
        const versionText = a.version != null ? `v${a.version}` : a.bot_version != null ? `Bot v${a.bot_version}` : null;
        const availabilityText =
          a.availability != null
            ? String(a.availability)
            : a.downloadable === false
              ? "仅本地"
              : a.previewable === true
                ? "可在线预览"
                : null;
        const retentionText = a.retention || (a.pinned === true ? "已固定保留" : null);
        const rangeText =
          a.range == null
            ? null
            : typeof a.range === "object"
              ? `${a.range.start ?? ""}..${a.range.end ?? ""}`
              : String(a.range);
        const refText = a.ref != null && String(a.ref).trim() ? String(a.ref).trim() : null;
        const activeContent = isActiveArtifactContentType(a.contentType || a.type, name);
        // CRITICAL:
        // 1) ref is NOT an accepted download/preview URL.
        // 2) Active content (HTML/SVG/XML/JS) MUST NEVER be previewed or executed inline (download attachment only).
        const canPreview = Boolean(aid) && a.previewable === true && !activeContent;
        const canDownload =
          Boolean(aid) &&
          scopeRaw !== "local-only" &&
          (a.downloadable === true || (a.downloadable === undefined && a.previewable === true && !refText));
        const isSel = selectedId === aid;

        const metaBits = [
          a.projectId ? `projectId：${a.projectId}` : null,
          a.teamId ? `teamId：${a.teamId}` : null,
          a.contentType || a.type ? `类型：${a.contentType || String(a.type).toUpperCase()}` : null,
          sizeText ? `大小：${sizeText}` : null,
          versionText ? `版本：${versionText}` : null,
          digestText ? `SHA256：${String(digestText).slice(0, 12)}` : null,
          a.caseId ? `case：${a.caseId}` : null,
          a.attemptId ? `尝试：${a.attemptId}` : null,
          rangeText ? `范围：${rangeText}` : null,
          refText ? `引用：${refText}` : null,
          availabilityText ? `状态：${availabilityText}` : null,
          retentionText ? `保留：${retentionText}` : null,
        ].filter(Boolean);
        const pendingParentHtml =
          typeof window.renderPendingParentBadge === "function" ? window.renderPendingParentBadge(a) : "";

        return `<article class="art-index-row ${isSel ? "is-selected" : ""}" data-artifact-index-row="${esc(aid)}">
          <div class="art-index-main">
            <div class="art-index-head">
              <strong>${esc(name)}</strong>
              <span class="art-scope-badge ${isTeamScope ? "is-team" : ""}">${esc(scopeLabel)}</span>
              ${pendingParentHtml}
              ${isSynthetic ? '<span class="art-synth-badge">摘要预览</span>' : ""}
              ${activeContent ? '<span class="art-active-badge" data-active-content-warning>主动内容不内联执行，仅支持下载</span>' : ""}
            </div>
            ${a.summary ? `<small>${esc(a.summary)}</small>` : ""}
            <div class="art-index-meta">${metaBits.map((m) => `<span>${esc(m)}</span>`).join("")}</div>
          </div>
          <div class="actions">
            ${
              canPreview
                ? `<button type="button" class="plain" data-artifact-pick="${esc(aid)}" data-work-id="${esc(w.work_id)}">${icon("eye")}${isSel ? "预览中" : "查看预览"}</button>`
                : ""
            }
            ${
              canDownload
                ? `<button type="button" class="plain" data-artifact-download="${esc(aid)}" data-work-id="${esc(w.work_id)}" data-artifact-name="${esc(name)}" data-artifact-type="${esc(a.contentType || "")}">${icon("download")}下载</button>`
                : ""
            }
          </div>
        </article>`;
      })
      .join("");

    const activeDetailMeta = activeDetail?.artifact || null;
    const activeDetailIsUnsafe = activeDetail
      ? isActiveArtifactContentType(
          activeDetail.contentType || activeDetailMeta?.contentType || activeDetailMeta?.type,
          activeDetailMeta?.name || selectedId,
        )
      : false;
    const previewHtml =
      activeDetail && (activeDetailMeta?.artifact_id || activeDetailMeta?.artifactId) === selectedId
        ? `<div class="artifact-preview" style="margin-top:10px">
            <div class="artifact-preview-head">
              <div>
                <strong>${icon("eye")} ${esc(activeDetailMeta?.name || selectedId)}</strong>
                ${activeDetailMeta?.summary ? `<small>${esc(activeDetailMeta.summary)}</small>` : ""}
              </div>
              <button type="button" data-artifact-download="${esc(selectedId)}" data-work-id="${esc(w.work_id)}" data-artifact-name="${esc(activeDetailMeta?.name || "")}" data-artifact-type="${esc(activeDetail.contentType || activeDetailMeta?.contentType || "")}">${icon("download")}下载</button>
            </div>
            ${
              activeDetailIsUnsafe
                ? '<div class="await" data-active-content-blocked><p>主动内容不内联执行，仅支持下载。</p></div>'
                : `<pre class="artifact-code"><code>${esc(activeDetail.content || "")}</code></pre>`
            }
          </div>`
        : "";

    listContent = `<div class="art-index-list" role="list">${rowsHtml}</div>${previewHtml}`;
  }

  const teamIdForRetention = resolveArtifactsTeamId(items);
  const retentionHtml = renderRetentionPreviewHtml(teamIdForRetention);

  return `<section class="art-index-card" id="monitor-artifacts-index" aria-label="产物索引视图">
    <div class="spread">
      <div>
        <h2>${icon("artifact")} 5 · 产物索引视图 · ${esc(w.title)} <span class="ver-pill">${items ? `${items.length} 项` : "待加载"}</span></h2>
        <small>列表仅展示已授权索引元数据（不内联正文）；缺失层级或后端未返回字段绝不伪造占位。</small>
      </div>
      <button type="button" class="plain" data-action="refresh-artifacts" data-work-id="${esc(w.work_id)}">${icon("refresh")}刷新索引</button>
    </div>
    <nav class="art-hierarchy" aria-label="产物归属层级">
      ${hierLevels
        .map(
          ([lvl, val], idx) =>
            `${idx > 0 ? '<span class="art-hier-sep" aria-hidden="true">→</span>' : ""}<span class="art-hier-node"><small>${esc(lvl)}</small><b>${esc(val)}</b></span>`,
        )
        .join("")}
    </nav>
    ${retentionHtml}
    ${listContent}
  </section>`;
}

const skyPanelActive = () => ui.view === "monitor" && ui.monitorPanel === "skypilot";
const skyPrincipal = () =>
  ui.serverSession?.login_mode === "local"
    ? ui.serverSession?.principal
    : ui.team?.principal || ui.serverSession?.principal;
const skyScope = (p = skyPrincipal()) =>
  JSON.stringify([
    ui.devMode, ui.serverSession?.configured, ui.serverSession?.authenticated,
    ui.serverSession?.login_mode,
    p?.corpId, p?.teamId, p?.team, p?.member, p?.handle, p?.role, p?.permissions,
  ]);

function skyTarget(raw) {
  if (typeof raw !== "string" || /[\s\\?#\x00-\x1f\x7f]/.test(raw)) return null;
  const authority = /^https?:\/\/([^/]+)/i.exec(raw)?.[1];
  if (!authority || authority.includes("@") || (authority.includes(":") && !/:\d+$/.test(authority))) return null;
  try {
    const url = new URL(raw);
    if (!url.hostname || url.username || url.password || url.search || url.hash) return null;
    return url;
  } catch {
    return null;
  }
}

function clearSkyDashboard() {
  ui.skyDashboard = null;
}

function blockSkyDashboard(reason, blockedReason = reason) {
  clearSkyDashboard();
  if (!skyPanelActive()) return;
  ui.skyDashboard = { scope: skyScope(), reason, blockedReason };
  render();
  if (document.activeElement === document.body) $(".sky-panel [role=status]")?.focus();
}

async function loadSkyDashboard(target = null) {
  const previous = ui.skyDashboard;
  clearSkyDashboard();
  if (!skyPanelActive()) return;
  if (!ui.serverSession?.configured && ui.serverSession?.login_mode !== "local") {
    return blockSkyDashboard("server_only", "sky_pilot_unconfigured");
  }
  const principal = skyPrincipal();
  if (!ui.serverSession?.authenticated || !principal || ui.busyScopes.has("signout")) {
    return blockSkyDashboard("login", "fow_session_required");
  }

  const state = { scope: skyScope(), pending: true };
  ui.skyDashboard = state;
  const current = () => ui.skyDashboard === state && skyPanelActive() && skyScope() === state.scope;
  render();
  try {
    const data = await api("/skypilot/dashboard");
    if (!current()) return;
    if (data?.configured === false) {
      return blockSkyDashboard(data.reason || "missing", data.blockedReason || data.reason || "missing");
    }
    const url = data?.configured === true && skyTarget(data.url);
    if (!url) return blockSkyDashboard("invalid", data?.blockedReason || "invalid_dashboard_url");
    if (url.protocol !== "https:") return blockSkyDashboard("insecure", "insecure_dashboard_url");

    const session = await api("/server/session");
    if (!current()) return;
    if (!session.authenticated) return blockSkyDashboard("login", "fow_session_required");
    if (!session.principal || skyScope(session.principal) !== state.scope) {
      return blockSkyDashboard("changed", "session_changed");
    }
    state.pending = false;
    if (target && previous?.scope === state.scope && !previous.pending && !previous.reason) {
      if (target === "_blank" && !navigator.userActivation?.isActive) {
        state.notice = "核验耗时较长，请再次点击打开。";
      } else {
        const link = document.createElement("a");
        link.href = url.href;
        link.target = target;
        link.rel = "noopener noreferrer";
        link.click();
        if (target === "_blank") state.notice = "如果新窗口未打开，请检查浏览器的弹窗设置。";
      }
    }
    render();
    if (target && document.activeElement === document.body) $(".sky-open")?.focus();
  } catch (error) {
    if (!current()) return;
    const reason = error.status === 401 ? "login" : error.status === 403 ? "forbidden" : "unavailable";
    blockSkyDashboard(reason, error.blockedReason || error.reason || reason);
  }
}

window.addEventListener("pagehide", clearSkyDashboard);
window.addEventListener("pageshow", (event) => {
  if (event.persisted && skyPanelActive()) loadSkyDashboard();
});

function skyPilotDashboardPanel() {
  const info = ui.skyDashboard;
  if (!info || info.pending || info.scope !== skyScope()) {
    return `<section class="compare-section sky-panel"><div class="monitor-panel-loading" role="status">正在核验当前团队的 SkyPilot 访问权限…</div></section>`;
  }
  if (info.reason) {
    const messages = {
      server_only: ["本地模式不提供 SkyPilot 入口", "请连接团队服务器并登录。"],
      login: ["尚未登录或会话已过期", "请重新登录 FOW 后再试。"],
      changed: ["团队会话已切换", "请重新加载工作台，确认当前团队后再试。"],
      forbidden: ["当前用户没有 SkyPilot 入口权限", "请联系团队管理员确认成员资格和执行权限。"],
      missing: ["当前团队尚未配置 SkyPilot 入口", "请联系管理员为当前团队配置 Dashboard 地址。"],
      disabled: ["当前团队已停用 SkyPilot 入口", "如需访问，请联系团队管理员。"],
      insecure: ["HTTP 传输未加密，已阻止打开", "请勿在此地址登录。请联系 IT 提供可信的 HTTPS 入口。"],
      invalid: ["SkyPilot 面板地址配置无效", "请管理员检查地址，确保使用 HTTPS，且不含凭据、查询参数或片段。"],
      unavailable: ["无法核验 SkyPilot 访问权限", "请检查团队服务器连接后点击“刷新监控”。"],
    };
    const [title, detail] = Object.hasOwn(messages, info.reason) ? messages[info.reason] : messages.unavailable;
    return `<section class="compare-section sky-panel"><div class="sky-panel-title"><h2>${icon("monitor")}SkyPilot TPU</h2><span class="meta-chip">只读入口</span></div><div class="await" role="status" tabindex="-1" data-blocked-reason="${esc(info.blockedReason || info.reason)}"><h3>${title}</h3><p>${detail}</p><small>blockedReason: <code>${esc(info.blockedReason || info.reason)}</code></small></div></section>`;
  }
  const fallback = info.notice && !window.chrome?.webview
    ? `<button type="button" data-action="open-sky-here">重新核验并在当前页打开</button>` : "";
  return `<section class="compare-section sky-panel" aria-label="SkyPilot TPU Dashboard 只读入口">
    <div class="sky-panel-title"><h2>${icon("monitor")}SkyPilot TPU</h2><span class="meta-chip">HTTPS</span></div>
    <div class="sky-dashboard-notice"><span>${icon("check")}SkyPilot 需要独立登录。请确认网址可信后，在 SkyPilot 登录页输入自己的账号和密码。</span><span>FOW 仅核验团队入口权限，不收集或保存 SkyPilot 密码，也不向上游转发身份或凭据。</span></div>
    <div class="actions"><button type="button" class="primary sky-open" data-action="check-sky-dashboard">${icon("right")}核验权限并在新窗口打开 Dashboard</button>${fallback}</div>
    ${info.notice ? `<p class="sub" role="status">${esc(info.notice)}</p>` : ""}</section>`;
}

function fowMonitorPanelView() {
  const works = Array.isArray(ui.works) ? ui.works : [];
  const operations = Array.isArray(ui.operations) ? ui.operations : [];
  const records = Array.isArray(ui.team?.records)
    ? ui.team.records.filter((item) => ["feature", "backlog", "fow_feature"].includes(item?.kind))
    : [];
  const server = ui.team
    ? `${ui.team.error ? "reconcile error" : "connected"} · cursor ${ui.team.cursor ?? "—"}`
    : "local-only; no team reconcile state exposed";
  const update = ui.update?.available
    ? `update available (${ui.update.version || "version not exposed"})`
    : `current app v${ui.appVersion || "—"}`;
  const statusLabel = (value) => String(value || "not reported");
  return `<section class="fow-monitor-panel" data-fow-monitor="true" aria-label="FOW maintenance monitor">
    <div class="fow-monitor-scope"><b>FOW maintenance monitor</b><span>Separate from Project Overview; no project-owned records are merged here.</span></div>
    <div class="fow-monitor-grid">
      <section class="compare-section"><h2>Feature backlog</h2>
        ${records.length ? `<div class="fow-record-list">${records.map((record) => `<article data-fow-record="${esc(record.id || "")}"><strong>${esc(record.title || record.name || record.id || "Unnamed feature")}</strong><span class="status ${esc(statusLabel(record.status))}">${esc(statusLabel(record.status))}</span><small>${esc(record.owner || record.updated || "")}</small></article>`).join("")}</div>` : '<p class="sub" data-fow-records-empty>No FOW feature records are exposed by the current backend.</p>'}
      </section>
      <section class="compare-section"><h2>Persistent Runs</h2>
        ${works.length ? `<div class="fow-record-list">${works.slice(0, 12).map((work) => `<article data-fow-run="${esc(work.work_id || "")}"><strong>${esc(work.title || work.work_id)}</strong><span class="status ${esc(statusLabel(work.status))}">${esc(statusLabel(work.status))}</span><small>${esc(work.updated_at || work.created_by || "")}</small></article>`).join("")}</div>` : '<p class="sub">No persistent runs exposed.</p>'}
      </section>
      <section class="compare-section"><h2>Worker / WIP</h2>
        <p data-fow-running>${ui.running ? `Active run: ${esc(ui.running)}` : "No active local run"}</p>
        ${operations.length ? `<ul>${operations.slice(0, 8).map((item) => `<li><b>${esc(item.title || item.workId || "Work")}</b> · ${esc(item.nextAction || item.reason || item.status || "attention")}</li>`).join("")}</ul>` : '<p class="sub">No attention items exposed.</p>'}
      </section>
      <section class="compare-section"><h2>Server / reconcile</h2><p data-fow-reconcile>${esc(server)}</p><p class="sub">Hot-loading: the backend exposes no explicit hot-loading state.</p></section>
      <section class="compare-section"><h2>Release status</h2><p data-fow-release>${esc(update)}</p><p class="sub">Only the app update endpoint is shown; no release is inferred.</p></section>
    </div>
  </section>`;
}

function monitorCenterView() {
  const data = ui.compareData || { groups: [], runs: [], total: 0 };
  const groups = data.groups || [];
  const activeGroupKey =
    ui.monitorGroup && (ui.monitorGroup === "all" || groups.some((g) => g.group_key === ui.monitorGroup))
      ? ui.monitorGroup
      : "all";
  const visibleRuns =
    activeGroupKey === "all"
      ? data.runs || []
      : groups.find((g) => g.group_key === activeGroupKey)?.runs || [];
  const selectedRun =
    visibleRuns.find((r) => r.work_id === ui.monitorRunId) ||
    (data.runs || []).find((r) => r.work_id === ui.monitorRunId) ||
    visibleRuns[0] ||
    null;
  if (selectedRun && ui.monitorRunId !== selectedRun.work_id) {
    ui.monitorRunId = selectedRun.work_id;
  }
  const selectedWork = selectedRun ? byId(selectedRun.work_id) : null;
  const bestRatioVal = visibleRuns
    .map((r) => r.baseline_ratio)
    .filter((v) => Number.isFinite(v))
    .sort((a, b) => b - a)[0];
  const bestRoofVal = visibleRuns
    .map((r) => r.roofline_pct)
    .filter((v) => Number.isFinite(v))
    .sort((a, b) => b - a)[0];

  const ratioDisplay = (v) => (Number.isFinite(v) ? `${fmt(v, 3)}×` : "—");
  const roofDisplay = (v) => (Number.isFinite(v) ? `${fmt(v, 2)}%` : "—");
  const timeDisplay = (v) => (Number.isFinite(v) ? ms(v) : "—");

  const panel = ui.monitorPanel || "kernels";
  const headingTitle =
    panel === "fow"
      ? "FOW maintenance monitor"
      : panel === "bots"
      ? "Bot 监控总览"
      : panel === "skypilot"
        ? "SkyPilot TPU"
        : "Kernels 优化总览";
  const headingSub =
    panel === "fow"
      ? "FOW feature backlog, persistent runs, worker/WIP, server reconcile and release state. This scope excludes Project Overview data."
      : panel === "bots"
      ? "实时俯瞰全部 Bot 的协作唤起拓扑、工作状态、记忆刷新计划与近期请求摘要。"
      : panel === "skypilot"
        ? "查看部署配置提供的 SkyPilot TPU Dashboard 入口。该入口只读，不在 FOW 内嵌或代理上游页面。"
        : "聚焦端到端时间、Roofline 达成率、与 Baseline 比值、缩略版优化思路与产物浏览，支持按 Kernel / Shape / Dtype / 硬件分组跨 Run 对比。";

  return `<section class="page monitor-center">
    <div class="heading">
      <div>
        <h1>监控中心 · ${headingTitle}</h1>
        <p class="sub">${headingSub}</p>
      </div>
      <div class="actions">
        <button type="button" class="plain" data-action="refresh-monitor">${icon("refresh")}刷新监控</button>
        ${panel === "kernels" && selectedWork ? `<button type="button" class="primary" data-id="${esc(selectedWork.work_id)}">${icon("right")}打开选中任务</button>` : ""}
      </div>
    </div>
    <div class="monitor-tabs" role="tablist" aria-label="监控类型">
      <button type="button" class="filter-pill ${panel === "bots" ? "active" : ""}" data-monitor-panel="bots" role="tab" aria-selected="${panel === "bots"}">${icon("bot")}Bot 监控总览</button>
      <button type="button" class="filter-pill ${panel === "kernels" ? "active" : ""}" data-monitor-panel="kernels" role="tab" aria-selected="${panel === "kernels"}">${icon("chart")}Kernels 监控</button>
      <button type="button" class="filter-pill ${panel === "skypilot" ? "active" : ""}" data-monitor-panel="skypilot" role="tab" aria-selected="${panel === "skypilot"}">${icon("monitor")}SkyPilot TPU</button>
      <button type="button" class="filter-pill ${panel === "fow" ? "active" : ""}" data-monitor-panel="fow" role="tab" aria-selected="${panel === "fow"}">${icon("layers")}FOW 维护监控</button>
    </div>
    ${panel === "fow" ? fowMonitorPanelView() : panel === "bots" ? (typeof window.botMonitorPanelView === "function" ? window.botMonitorPanelView() : "") : panel === "skypilot" ? skyPilotDashboardPanel() : `
    ${stats([
      [
        "1 · 端到端 / 主核时间",
        selectedRun ? timeDisplay(selectedRun.e2e_time_ms ?? selectedRun.kernel_time_ms) : "—",
        selectedRun && selectedRun.kernel_time_ms != null && selectedRun.kernel_time_ms !== selectedRun.e2e_time_ms
          ? `TPU 主核 P50 ${timeDisplay(selectedRun.kernel_time_ms)}`
          : "缺失指标显示 —（绝不零填充）",
        "clock",
      ],
      [
        "2 · Roofline 达成率",
        selectedRun ? roofDisplay(selectedRun.roofline_pct) : "—",
        bestRoofVal != null ? `本组最高 ${roofDisplay(bestRoofVal)}` : "仅展示已实测 Roofline",
        "chart",
      ],
      [
        "3 · 与 Baseline 比值",
        selectedRun ? ratioDisplay(selectedRun.baseline_ratio) : "—",
        bestRatioVal != null ? `本组最高加速 ${ratioDisplay(bestRatioVal)}` : "缺失比值显示 —（绝不零填充）",
        "compare",
      ],
      [
        "已纳管对比任务",
        String(data.total || 0),
        `${groups.length} 个硬件/算子分组`,
        "cpu",
      ],
    ])}

    ${
      selectedRun
        ? `<section class="opt-summary-card monitor-focus-card">
            <div class="spread">
              <div>
                <h3>${icon("sparkles")} 4 · 缩略版优化思路 · ${esc(selectedRun.title)}</h3>
                <small>${esc(selectedRun.kernel)} · ${esc(selectedRun.shape)} · ${esc(selectedRun.dtype)} · ${esc(selectedRun.hardware)}</small>
              </div>
              <span class="status ${esc(selectedRun.status)}">${esc(statuses[selectedRun.status] || selectedRun.status)}</span>
            </div>
            <p>${esc(selectedRun.optimization_summary || "暂无优化思路摘要。")}</p>
          </section>`
        : ""
    }

    <section class="compare-section" aria-label="跨 Run 对比">
      <div class="spread" style="margin-bottom:10px;flex-wrap:wrap">
        <h2>${icon("compare")} 跨 Run 对比（按 Kernel / Shape / Dtype / Hardware 分组）</h2>
        <div class="pill-group compare-group-tabs" role="tablist">
          <button type="button" class="filter-pill ${activeGroupKey === "all" ? "active" : ""}" data-monitor-group="all">全部分组 (${data.total || 0})</button>
          ${groups
            .map(
              (g) =>
                `<button type="button" class="filter-pill ${activeGroupKey === g.group_key ? "active" : ""}" data-monitor-group="${esc(g.group_key)}">${esc(g.kernel)} · ${esc(g.hardware)} (${g.runs.length})</button>`,
            )
            .join("")}
        </div>
      </div>
      ${
        visibleRuns.length
          ? `<div class="table-scroll">
              <table class="measurements compare-table">
                <thead>
                  <tr>
                    <th>任务</th>
                    <th>Kernel / Shape / Dtype / 硬件</th>
                    <th>端到端时间</th>
                    <th>Roofline 达成率</th>
                    <th>与 Baseline 比值</th>
                    <th>缩略版优化思路</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  ${visibleRuns
                    .map((r) => {
                      const isSel = selectedRun && r.work_id === selectedRun.work_id;
                      const roofBar = Number.isFinite(r.roofline_pct)
                        ? `<div class="mini-roof-bar"><i style="width:${Math.min(100, Math.max(0, r.roofline_pct))}%"></i></div>`
                        : "";
                      return `<tr class="${isSel ? "is-selected-row" : ""}">
                        <td>
                          <button type="button" class="link" data-monitor-run="${esc(r.work_id)}">${esc(r.title)}</button>
                          <small>${esc(statuses[r.status] || r.status)} · ${r.trials_used}/${r.max_trials ?? "—"} 轮</small>
                        </td>
                        <td><b>${esc(r.kernel)}</b><small>${esc(r.shape)} · ${esc(r.dtype)} · ${esc(r.hardware)}</small></td>
                        <td><strong>${timeDisplay(r.e2e_time_ms ?? r.kernel_time_ms)}</strong></td>
                        <td><strong>${roofDisplay(r.roofline_pct)}</strong>${roofBar}</td>
                        <td class="${Number.isFinite(r.baseline_ratio) && r.baseline_ratio >= 1 ? "good" : ""}"><strong>${ratioDisplay(r.baseline_ratio)}</strong></td>
                        <td class="opt-cell">${esc(r.optimization_summary || "—")}</td>
                        <td><button type="button" class="plain" data-id="${esc(r.work_id)}">详情 ${icon("right")}</button></td>
                      </tr>`;
                    })
                    .join("")}
                </tbody>
              </table>
            </div>`
          : `<div class="await"><h2>暂无可对比的运行任务</h2><p>创建并运行 PallasKernels、CPU Attention 或 LLOScope 任务后，这里会自动按算子、形状、精度与硬件分组对比。</p><button class="primary" data-action="new">${icon("plus")}新建任务</button></div>`
      }
    </section>

    ${
      selectedWork
        ? `<div class="monitor-artifacts-wrap">
            ${renderMonitorArtifactsIndex(selectedWork, selectedRun)}
          </div>`
        : ""
    }
    `}
  </section>`;
}
