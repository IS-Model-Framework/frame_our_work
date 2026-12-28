// Data points and their hit targets share coordinates. Failed trials never enter the latency series.
function latencyChart(rows, base, goal, selected) {
  const W = 700,
    H = 174,
    left = 44,
    right = 29,
    top = 18,
    bottom = 143;
  const numbers = [base, goal, ...rows.map((r) => r.ms)].filter(Number.isFinite);
  const min = Math.min(...numbers),
    max = Math.max(...numbers);
  const range = Math.max(max - min, max * 0.04);
  const start = Math.max(0, min - range * 0.13),
    end = max + range * 0.13;
  const x = (i) => left + ((W - left - right) * (i + 0.5)) / rows.length;
  const y = (v) => bottom - ((v - start) * (bottom - top)) / (end - start);
  const axis = Array.from({ length: 5 }, (_, i) => {
    const val = start + (i * (end - start)) / 4;
    return `<path class="grid" d="M${left} ${y(val)}H${W - right}"/><text x="${left - 10}" y="${y(val) + 4}" text-anchor="end">${val.toFixed(1)}</text>`;
  }).join("");
  const labels = rows
    .map((r, i) =>
      !i || rows.length <= 12 || (i + 1) % 2 === 0
        ? `<text x="${x(i)}" y="165" text-anchor="middle">${r.tag}</text>`
        : "",
    )
    .join("");
  const dividers = rows
    .map((r, i) =>
      i && r.round !== rows[i - 1].round
        ? `<path class="divider" d="M${(x(i - 1) + x(i)) / 2} 8V${bottom}"/>`
        : "",
    )
    .join("");
  let line = "",
    bestLine = "",
    best = Infinity;
  const points = rows
    .map((r, i) => {
      if (r.ms == null)
        return r.failed ? `<path d="M${x(i) - 4} ${bottom - 9}l8 8m-8 0 8-8" class="cross"/>` : "";
      line += `${i && rows[i - 1].ms != null ? "L" : "M"}${x(i)} ${y(r.ms)}`;
      best = Math.min(best, r.ms);
      bestLine += bestLine ? `H${x(i)}V${y(best)}` : `M${x(i)} ${y(best)}`;
      return `${r === selected ? `<circle cx="${x(i)}" cy="${y(r.ms)}" r="10" class="halo"/>` : ""}<circle class="point ${r.won ? "won" : ""}" cx="${x(i)}" cy="${y(r.ms)}" r="${r === selected ? 5.4 : 4.2}"/>`;
    })
    .join("");
  const hits = rows
    .map((r, i) => {
      const label = `试验 ${r.tag} · ${r.ms != null ? r.ms.toFixed(3) + " ms" : r.failed ? "未通过" : "待测"}`;
      return `<button class="hit" data-select="${r.i}" title="${label}" aria-label="${label}" aria-pressed="${r === selected}" style="left:${(100 * x(i)) / W}%;width:${Math.min(6, 89 / rows.length)}%"></button>`;
    })
    .join("");
  return `<div class="plot"><svg viewBox="0 0 ${W} ${H}" aria-hidden="true" preserveAspectRatio="none">
    ${axis}${dividers}<path class="base-line" d="M${left} ${y(base)}H${W - right}"/>
    <path class="goal-line" d="M${left} ${y(goal)}H${W - right}"/>
    <path class="series" d="${line}"/><path class="best-line" d="${bestLine}"/>${points}${labels}
  </svg>${hits}</div>`;
}
