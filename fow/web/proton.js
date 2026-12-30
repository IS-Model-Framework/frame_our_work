"use strict";

const PROTON = "proton-samples-cpu-v1";
const PROTON_NAME = "ProtoSamples的TPU验证";
const isProton = (w) => !!w && specOf(w)?.execution_profile_id === PROTON;
const protonPhase = (w) => ({ draft: "待确认", contract_frozen: "待启动", archived: "验证通过", no_winner: "验证未通过" })[w.status] || "执行中";
const protonStates = { passed: "通过", failed: "失败", skipped: "跳过", blocked: "阻塞" };

function protonTemplate(header, tabs) {
  const existing = ui.works.find(isProton);
  return `<section class="page templates-page">${header}${tabs}
    <div class="template-head"><h2>${PROTON_NAME} · v1</h2>
      ${existing ? `<button data-id="${esc(existing.work_id)}">打开本机任务</button>` : btn("proton-create", "新建 CPU 验证草稿", "plus", "primary")}
    </div>
    <p>白区本机验证。仅使用 CPU，不连接 TPU 或远程执行服务。</p>
    <ol><li>从固定的 ProtonSamples 版本发现完整 pytest 清单，冻结后仅执行一次。</li>
    <li>执行所有未标记为 <code>tpu</code> 的用例，保留跳过项和原始日志。</li>
    <li>两步均由 <code>code_only</code> 控制。只有所有 CPU 用例通过且进程正常退出，验证才通过。</li></ol>
  </section>`;
}

function protonPanel(w) {
  const { workload: spec } = specOf(w);
  const output = w.calls?.[0]?.result?.output;
  const counts = output?.summary.counts;
  const files = w.calls?.[0]?.result?.artifacts || [];
  const excluded = spec.cases.filter((item) => item.tpu).length;
  const actionButton = w.draft ? btn("freeze", "确认并冻结清单", "check", "primary")
    : w.status === "contract_frozen" ? btn("start", "启动一次 CPU 验证", "play", "primary") : "";
  const measured = (v) => Number.isFinite(v) ? fmt(v, 3) : "缺失";
  return `<section class="page proton-panel">
    <div class="spread"><h1>${esc(w.title)}</h1>${label(w)}${actionButton}</div>
    <p class="sub">白区 · CPU · code_only · Run <code>${esc(w.work_id)}</code></p>
    <p>ProtonSamples · origin/main <code>${esc(spec.sha)}</code></p>
    <p>${spec.total} 例，CPU 选中 ${spec.total - excluded} 例，跳过 ${excluded} 例 TPU 专用项。${output ? `总耗时 ${fmt(output.summary.elapsedMs / 1000, 2)} 秒。` : "冻结后仅可启动一次。"}</p>
    ${files.length ? `<div class="actions">${files.map(({ artifactId }) => `<button data-proton-file="${esc(artifactId)}">${icon("download")}${esc(artifactId)}</button>`).join("")}</div>` : ""}
    <h2 class="module">${output ? "逐例结果" : "发现清单"}</h2>
    ${output ? `<p>${Object.entries(protonStates).map(([key, text]) => `${text} ${counts[key]}`).join("　")}　pytest 退出码 ${output.summary.exitCode ?? "缺失"}</p>
      <p class="sub">失败含 pytest 准备或清理阶段错误，阻塞指缺少完整报告。执行耗时只计测试体，编译时间累计整个用例的 JAX 后端编译事件，无事件时标为缺失。</p>` : ""}
    <div class="actions"><input type="search" id="proton-query" aria-label="搜索用例" placeholder="查找用例路径或名称">
      ${counts ? `<select id="proton-state" aria-label="按结果筛选"><option value="">全部 ${spec.total}</option>${Object.entries(protonStates).map(([key, text]) => `<option value="${key}">${text} ${counts[key]}</option>`).join("")}</select>` : ""}
      <span role="status" id="proton-matched"></span></div>
    <div class="table-scroll"><table aria-label="CPU 验证用例"><thead><tr><th>用例</th><th>状态</th>${output ? "<th>执行 (ms)</th><th>编译 (ms)</th><th>证据</th>" : ""}</tr></thead>
    <tbody>${(output?.cases || spec.cases).map((row) => {
      const [path, ...name] = row.id.split("::");
      return `<tr data-outcome="${esc(row.status || "")}"><td><small>${esc(path)}</small><br><code>${esc(name.join("::"))}</code></td>
        <td>${protonStates[row.status] || (row.tpu ? "跳过 TPU" : "待执行")}</td>
        ${output ? `<td>${measured(row.executionMs)}</td><td>${measured(row.compileMs)}</td><td><button data-proton-file="${esc(row.artifact)}">日志与产物</button></td>` : ""}</tr>`;
    }).join("")}</tbody></table></div>
    <section id="proton-log" tabindex="-1" hidden></section>
  </section>`;
}

document.addEventListener("input", (event) => {
  if (!["proton-query", "proton-state"].includes(event.target.id)) return;
  const text = $("#proton-query").value.trim().toLowerCase();
  const state = $("#proton-state")?.value;
  let shown = 0;
  for (const row of document.querySelectorAll(".proton-panel tbody tr")) {
    row.hidden = !!(state && row.dataset.outcome !== state) || !row.cells[0].textContent.toLowerCase().includes(text);
    if (!row.hidden) shown++;
  }
  $("#proton-matched").textContent = `匹配 ${shown} 例`;
});

async function protonAction(d, w) {
  if (d.action === "proton-create") {
    const work = await api("/works", { profile: PROTON, title: PROTON_NAME, objective: "全量 CPU 验证 · pytest -m not tpu" });
    await sync(true);
    navigate("detail", work.work_id);
    return true;
  }
  const file = d.protonFile;
  const { content } = await api(`/runs/${w.work_id}/artifacts/${encodeURIComponent(file)}`);
  if (file.startsWith("case-")) {
    const row = JSON.parse(content);
    if (d.save) {
      downloadJson(row, file);
      return true;
    }
    const log = $("#proton-log");
    log.hidden = false;
    log.innerHTML = `<div class="spread"><h2>用例日志</h2><button data-proton-file="${esc(file)}" data-save="1">${icon("download")}${esc(file)}</button></div><pre>${esc(row.log)}</pre>`;
    log.focus();
  } else if (file.endsWith(".json")) downloadJson(JSON.parse(content), file);
  else {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([content], { type: "text/plain;charset=utf-8" }));
    a.download = file;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  return true;
}
