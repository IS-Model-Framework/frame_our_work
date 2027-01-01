"use strict";
/* Authentic Catppuccin-style 16x16 vector icon library.
 * Strokes bind to CSS custom properties (--ctp-*) so every icon automatically
 * adapts between Catppuccin Latte (Light) and Catppuccin Mocha (Dark).
 */
const CTP_ICONS = {
  // Navigation & shell
  grid: `<rect x="2" y="2" width="5" height="5" rx="1.2" stroke="var(--ctp-blue)"/><rect x="9" y="2" width="5" height="5" rx="1.2" stroke="var(--ctp-teal)"/><rect x="2" y="9" width="5" height="5" rx="1.2" stroke="var(--ctp-peach)"/><rect x="9" y="9" width="5" height="5" rx="1.2" stroke="var(--ctp-mauve)"/>`,
  pulse: `<path stroke="var(--ctp-peach)" d="M1.5 8.5h2.7l1.7-4.7 2.6 8.4 1.9-4.7h4.1"/><circle cx="13.8" cy="7.5" r="1" fill="var(--ctp-red)" stroke="none"/>`,
  stack: `<path stroke="var(--ctp-green)" d="M2 5.2 8 2.2l6 3-6 3-6-3Z"/><path stroke="var(--ctp-teal)" d="m2 8.2 6 3 6-3"/><path stroke="var(--ctp-sapphire)" d="m2 11.2 6 3 6-3"/>`,
  fork: `<path stroke="var(--ctp-mauve)" d="M4.5 5.2v5.6m7-5.6c0 3.2-7 1.8-7 5.6"/><circle cx="4.5" cy="3.6" r="1.6" stroke="var(--ctp-blue)"/><circle cx="11.5" cy="3.6" r="1.6" stroke="var(--ctp-teal)"/><circle cx="4.5" cy="12.4" r="1.6" stroke="var(--ctp-peach)"/>`,
  gear: `<path stroke="var(--ctp-sapphire)" d="M6.4 1.8h3.2l.4 1.6 1.3.6 1.5-.6 1.6 2.7-1.2 1.1v1.6l1.2 1.1-1.6 2.7-1.5-.6-1.3.6-.4 1.6H6.4L6 12.6l-1.3-.6-1.5.6-1.6-2.7 1.2-1.1V7.2L1.6 6.1l1.6-2.7 1.5.6 1.3-.6Z"/><circle cx="8" cy="8" r="2.2" stroke="var(--ctp-text)"/>`,
  plus: `<path stroke="currentColor" d="M8 3.2v9.6M3.2 8h9.6"/>`,
  sun: `<circle cx="8" cy="8" r="3" stroke="var(--ctp-yellow)"/><path stroke="var(--ctp-peach)" d="M8 1.6v1.5m0 9.8v1.5M1.6 8h1.5m9.8 0h1.5M3.5 3.5l1.1 1.1m6.8 6.8 1.1 1.1m0-9-1.1 1.1M4.6 11.4l-1.1 1.1"/>`,
  moon: `<path stroke="var(--ctp-lavender)" d="M12.8 9.8A5.2 5.2 0 0 1 6.2 3.2a5.5 5.5 0 1 0 6.6 6.6Z"/><path stroke="var(--ctp-yellow)" d="M11.8 3.2v2m-1-1h2"/>`,
  monitor: `<rect x="1.8" y="2.5" width="12.4" height="8.5" rx="1.6" stroke="var(--ctp-sapphire)"/><path stroke="var(--ctp-text)" d="M5.5 13.8h5M8 11v2.8"/><path stroke="var(--ctp-teal)" d="M4.5 7.5h2l1-2 1.4 3.2 1.1-1.7h1.5"/>`,
  team: `<circle cx="5.8" cy="5.5" r="2.1" stroke="var(--ctp-blue)"/><path stroke="var(--ctp-blue)" d="M2 13.2c.4-2.2 1.8-3.4 3.8-3.4s3.4 1.2 3.8 3.4"/><circle cx="11.2" cy="6.2" r="1.6" stroke="var(--ctp-teal)"/><path stroke="var(--ctp-teal)" d="M10.4 10.1c1.7.2 3 1.2 3.4 3.1"/>`,

  // Business profiles & hardware
  cpu: `<rect x="4" y="4" width="8" height="8" rx="1.4" stroke="var(--ctp-mauve)"/><rect x="6.2" y="6.2" width="3.6" height="3.6" rx="0.6" stroke="var(--ctp-sapphire)"/><path stroke="var(--ctp-text)" d="M6.2 1.8V4m3.6-2.2V4M6.2 12v2.2M9.8 12v2.2M1.8 6.2H4m-2.2 3.6H4M12 6.2h2.2M12 9.8h2.2"/>`,
  shield: `<path stroke="var(--ctp-teal)" d="M8 1.7 13.5 3.8v4.3c0 3.3-2.3 5.3-5.5 6.3-3.2-1-5.5-3-5.5-6.3V3.8Z"/><path stroke="var(--ctp-green)" d="m5.5 8 1.7 1.7 3.5-3.6"/>`,
  plug: `<path stroke="var(--ctp-peach)" d="M6 2v3.2M10 2v3.2M4.2 5.2h7.6v2.6a3.8 3.8 0 0 1-7.6 0Z"/><path stroke="var(--ctp-yellow)" d="M8 11.6v2.6"/>`,
  flask: `<path stroke="var(--ctp-teal)" d="M6 2h4M6.8 2v4.3L3.1 12.6a1.1 1.1 0 0 0 1 1.6h7.8a1.1 1.1 0 0 0 1-1.6L9.2 6.3V2"/><path stroke="var(--ctp-lavender)" d="M5.1 10.2h5.8"/>`,

  // Workflow stages
  contract: `<path stroke="var(--ctp-text)" d="M3.2 2h6.6l3 3v9H3.2Z"/><path stroke="var(--ctp-blue)" d="M9.8 2v3h3M5.4 8.2h5.2M5.4 10.8h3.4"/><path stroke="var(--ctp-green)" d="m9.6 11.4 1.1 1.1 2.2-2.2"/>`,
  sparkles: `<path stroke="var(--ctp-peach)" d="M8 2.2 9.3 6 13 7.3 9.3 8.6 8 12.4 6.7 8.6 3 7.3 6.7 6Z"/><path stroke="var(--ctp-yellow)" d="M12.6 2.5v2.2m-1.1-1.1h2.2M3.6 11v1.8m-.9-.9h1.8"/>`,
  layers: `<path stroke="var(--ctp-sapphire)" d="M2.2 4.8 8 2l5.8 2.8L8 7.6Z"/><path stroke="var(--ctp-teal)" d="M2.2 8.2 8 11l5.8-2.8"/><path stroke="var(--ctp-text)" d="M2.2 11.2 8 14l5.8-2.8"/>`,
  compass: `<circle cx="8" cy="8" r="6" stroke="var(--ctp-sky)"/><path stroke="var(--ctp-peach)" d="m10.5 5.5-1.4 3.6-3.6 1.4 1.4-3.6Z"/>`,
  microscope: `<path stroke="var(--ctp-pink)" d="M7.2 2.2h2.4v4.6H7.2Z" transform="rotate(-24 8.4 4.5)"/><path stroke="var(--ctp-mauve)" d="M9.6 6.2a3.8 3.8 0 0 1 1.6 6.6"/><path stroke="var(--ctp-text)" d="M3 13.8h10M4.5 10.5h4.2"/>`,
  diff: `<path stroke="var(--ctp-text)" d="M4.2 1.8h7.6c1 0 1.8.8 1.8 1.8v8.8c0 1-.8 1.8-1.8 1.8H4.2c-1 0-1.8-.8-1.8-1.8V3.6c0-1 .8-1.8 1.8-1.8Z"/><path stroke="var(--ctp-green)" d="M6 6h4M8 4v4"/><path stroke="var(--ctp-red)" d="M6 11h4"/>`,
  loop: `<path stroke="var(--ctp-mauve)" d="M12.6 6.2A4.8 4.8 0 0 0 4 4.8M3.4 9.8A4.8 4.8 0 0 0 12 11.2"/><path stroke="var(--ctp-peach)" d="M12.8 3.2v3h-3M3.2 12.8v-3h3"/>`,
  archive: `<rect x="2" y="2.5" width="12" height="3.2" rx="1" stroke="var(--ctp-blue)"/><path stroke="var(--ctp-text)" d="M3.2 5.7v6.9c0 .7.6 1.2 1.2 1.2h7.2c.6 0 1.2-.5 1.2-1.2V5.7"/><path stroke="var(--ctp-green)" d="M6.4 9.2h3.2"/>`,
  diagnose: `<circle cx="7.2" cy="7.2" r="4.6" stroke="var(--ctp-lavender)"/><path stroke="var(--ctp-sky)" d="m10.8 10.8 3 3"/><path stroke="var(--ctp-teal)" d="M5.4 7.2h1.2l.8-1.5 1 2.8.6-1.3h1"/>`,

  // Assets, git, markdown, json
  git: `<path stroke="var(--ctp-peach)" d="m8.7 1.7 5.6 5.6a1 1 0 0 1 0 1.4l-5.6 5.6a1 1 0 0 1-1.4 0L1.7 8.7a1 1 0 0 1 0-1.4l5.6-5.6a1 1 0 0 1 1.4 0Z"/><path stroke="var(--ctp-text)" d="M7.5 5.2v5.6m0-4.2 2.4 2.4"/><circle cx="7.5" cy="5.2" r="0.9" fill="var(--ctp-text)" stroke="none"/><circle cx="7.5" cy="10.8" r="0.9" fill="var(--ctp-text)" stroke="none"/><circle cx="9.9" cy="9" r="0.9" fill="var(--ctp-text)" stroke="none"/>`,
  markdown: `<rect x="1.8" y="3" width="12.4" height="10" rx="1.4" stroke="var(--ctp-sapphire)"/><path stroke="var(--ctp-text)" d="M3.8 10.5v-5l1.8 2.4 1.8-2.4v5"/><path stroke="var(--ctp-blue)" d="M11.2 5.5v4.8m-1.6-1.6 1.6 1.6 1.6-1.6"/>`,
  json: `<path stroke="var(--ctp-yellow)" d="M5 2.5h-.5c-.7 0-1.3.6-1.3 1.3v2.3c0 .9-.7 1.7-1.4 1.9.7.2 1.4 1 1.4 1.9v2.3c0 .7.6 1.3 1.3 1.3H5m6-11h.5c.7 0 1.3.6 1.3 1.3v2.3c0 .9.7 1.7 1.4 1.9-.7.2-1.4 1-1.4 1.9v2.3c0 .7-.6 1.3-1.3 1.3H11"/><circle cx="6.2" cy="8" r="0.6" fill="var(--ctp-peach)" stroke="none"/><circle cx="8" cy="8" r="0.6" fill="var(--ctp-peach)" stroke="none"/><circle cx="9.8" cy="8" r="0.6" fill="var(--ctp-peach)" stroke="none"/>`,
  memory: `<path stroke="var(--ctp-yellow)" d="M8 2a4.2 4.2 0 0 0-2.6 7.5c.5.4.8 1 .8 1.7h3.6c0-.7.3-1.3.8-1.7A4.2 4.2 0 0 0 8 2Z"/><path stroke="var(--ctp-peach)" d="M6.4 13.5h3.2"/>`,
  database: `<ellipse cx="8" cy="4" rx="5.5" ry="2" stroke="var(--ctp-yellow)"/><path stroke="var(--ctp-text)" d="M2.5 4v8c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2V4"/><path stroke="var(--ctp-peach)" d="M2.5 8c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2"/>`,

  // Actions & states
  refresh: `<path stroke="var(--ctp-sapphire)" d="M13.2 7.2A5.3 5.3 0 1 0 12 11.8"/><path stroke="var(--ctp-blue)" d="M13.4 3.5v3.8H9.6"/>`,
  right: `<path stroke="currentColor" d="m6 3.5 4.5 4.5L6 12.5"/>`,
  down: `<path stroke="currentColor" d="m3.5 6 4.5 4.5L12.5 6"/>`,
  check: `<path stroke="var(--ctp-green)" d="m3.2 8.4 3.1 3.1 6.5-6.8"/>`,
  pause: `<path stroke="var(--ctp-yellow)" d="M5.5 3.5v9m5-9v9"/>`,
  play: `<path stroke="var(--ctp-green)" d="M4.5 3.2v9.6L12.8 8Z"/>`,
  step: `<path stroke="var(--ctp-blue)" d="M3.5 3.5v9L10.5 8Z"/><path stroke="var(--ctp-teal)" d="M12.5 3.5v9"/>`,
  arrow: `<path stroke="currentColor" d="M3 8h10M9.2 4.2 13 8l-3.8 3.8"/>`,
  copy: `<rect x="5.5" y="5.5" width="8" height="8.5" rx="1.2" stroke="var(--ctp-blue)"/><path stroke="var(--ctp-subtext)" d="M3.5 10.5H3a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1h6.5a1 1 0 0 1 1 1v.5"/>`,
  close: `<path stroke="currentColor" d="m4.2 4.2 7.6 7.6m0-7.6-7.6 7.6"/>`,
  file: `<path stroke="var(--ctp-sapphire)" d="M3.5 2h6.2l3 3v9H3.5Z"/><path stroke="var(--ctp-text)" d="M9.7 2v3h3M5.8 8h4.4M5.8 10.8h4.4"/>`,
  chart: `<path stroke="var(--ctp-subtext)" d="M2.2 2.5v11h11.6"/><path stroke="var(--ctp-blue)" d="m4.5 10.5 3-3.2 2.4 2 3.5-4.3"/><circle cx="13.4" cy="5" r="1" fill="var(--ctp-teal)" stroke="none"/>`,
  clock: `<circle cx="8" cy="8" r="5.8" stroke="var(--ctp-sapphire)"/><path stroke="var(--ctp-peach)" d="M8 4.8V8l2.4 1.6"/>`,
  bolt: `<path stroke="var(--ctp-yellow)" d="M9.2 1.8 3.4 9h4.4l-.9 5.2L12.6 7H8.2Z"/>`,
  circle: `<circle cx="8" cy="8" r="5.5" stroke="var(--ctp-subtext)"/>`,
  search: `<circle cx="7" cy="7" r="4.6" stroke="var(--ctp-sapphire)"/><path stroke="var(--ctp-text)" d="m10.5 10.5 3.2 3.2"/>`,
  edit: `<path stroke="var(--ctp-peach)" d="m10.8 2.4 2.8 2.8-7.4 7.4-3.4.6.6-3.4Z"/><path stroke="var(--ctp-text)" d="m9.2 4 2.8 2.8"/>`,
  warn: `<path stroke="var(--ctp-yellow)" d="M8 2.2 14 13H2Z"/><path stroke="var(--ctp-peach)" d="M8 6.2v3"/><circle cx="8" cy="11.1" r="0.65" fill="var(--ctp-peach)" stroke="none"/>`,
  error: `<circle cx="8" cy="8" r="5.8" stroke="var(--ctp-red)"/><path stroke="var(--ctp-red)" d="m5.8 5.8 4.4 4.4m0-4.4-4.4 4.4"/>`,
  download: `<path stroke="var(--ctp-teal)" d="M8 2.5v7.6m-2.8-2.6L8 10.3l2.8-2.8"/><path stroke="var(--ctp-text)" d="M2.8 12.8h10.4"/>`,
  share: `<circle cx="12" cy="3.6" r="1.7" stroke="var(--ctp-blue)"/><circle cx="4" cy="8" r="1.7" stroke="var(--ctp-teal)"/><circle cx="12" cy="12.4" r="1.7" stroke="var(--ctp-mauve)"/><path stroke="var(--ctp-subtext)" d="m5.6 7.1 4.8-2.6M5.6 8.9l4.8 2.6"/>`,
  retire: `<circle cx="8" cy="8" r="5.8" stroke="var(--ctp-red)"/><path stroke="var(--ctp-red)" d="M4.2 4.2 11.8 11.8"/>`,
  sliders: `<path stroke="var(--ctp-subtext)" d="M2.5 4.2h11M2.5 8h11M2.5 11.8h11"/><circle cx="5.5" cy="4.2" r="1.5" fill="var(--surface)" stroke="var(--ctp-blue)"/><circle cx="10.5" cy="8" r="1.5" fill="var(--surface)" stroke="var(--ctp-mauve)"/><circle cx="6.5" cy="11.8" r="1.5" fill="var(--surface)" stroke="var(--ctp-teal)"/>`,
  bot: `<rect x="2.6" y="4.2" width="10.8" height="8.4" rx="2.2" stroke="var(--ctp-blue)"/><path stroke="var(--ctp-mauve)" d="M8 1.8v2.4"/><circle cx="8" cy="1.8" r="0.9" fill="var(--ctp-mauve)" stroke="none"/><circle cx="5.8" cy="8.2" r="1" fill="var(--ctp-teal)" stroke="none"/><circle cx="10.2" cy="8.2" r="1" fill="var(--ctp-teal)" stroke="none"/><path stroke="var(--ctp-text)" d="M6 10.6h4"/>`,
  users: `<circle cx="5.2" cy="5.2" r="1.9" stroke="var(--ctp-mauve)"/><path stroke="var(--ctp-mauve)" d="M1.8 12.8c.4-2 1.6-3.1 3.4-3.1s3 1.1 3.4 3.1"/><circle cx="11.1" cy="5.6" r="1.6" stroke="var(--ctp-teal)"/><path stroke="var(--ctp-teal)" d="M9.6 12.8c.3-1.6 1.2-2.6 2.6-2.8 1 .1 1.8.8 2.1 2.8"/>`,
  gate: `<path stroke="var(--ctp-yellow)" d="M2.5 13.2V3.8a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1v9.4"/><path stroke="var(--ctp-green)" d="M5.5 8.2 7.3 10l3.4-3.6"/><path stroke="var(--ctp-text)" d="M1.5 13.2h13"/>`,
  code: `<path stroke="var(--ctp-sapphire)" d="M5.5 4.2 2 8l3.5 3.8M10.5 4.2 14 8l-3.5 3.8"/><path stroke="var(--ctp-peach)" d="m9.2 3.2-2.4 9.6"/>`,
  prompt: `<path stroke="var(--ctp-mauve)" d="M2.5 13.5 10.2 5.8"/><path stroke="var(--ctp-peach)" d="M11.2 2.2v2.4m-1.2-1.2h2.4M13.2 6.8v2m-1-1h2M6.8 2.8v1.8m-.9-.9h1.8"/>`,
  artifact: `<path stroke="var(--ctp-teal)" d="M8 1.8 13.8 5v6L8 14.2 2.2 11V5Z"/><path stroke="var(--ctp-sapphire)" d="M2.2 5 8 8.2 13.8 5M8 8.2v6"/>`,
  compare: `<rect x="2" y="2.6" width="5" height="10.8" rx="1" stroke="var(--ctp-blue)"/><rect x="9" y="2.6" width="5" height="10.8" rx="1" stroke="var(--ctp-peach)"/><path stroke="var(--ctp-teal)" d="M4.5 6.2h0M11.5 9.8h0"/>`,
  eye: `<path stroke="var(--ctp-sapphire)" d="M1.8 8s2.4-4 6.2-4 6.2 4 6.2 4-2.4 4-6.2 4-6.2-4-6.2-4Z"/><circle cx="8" cy="8" r="1.8" stroke="var(--ctp-blue)"/>`,
  ban: `<circle cx="8" cy="8" r="5.8" stroke="var(--ctp-red)"/><path stroke="var(--ctp-red)" d="m4 4 8 8"/>`,
  send: `<path stroke="var(--ctp-blue)" d="M14 2.2 2.2 7.2l4.4 1.8 1.8 4.4Z"/><path stroke="var(--ctp-teal)" d="M6.6 9 14 2.2"/>`,
  activity: `<path stroke="var(--ctp-green)" d="M1.8 8h2.5l1.6-4.2 2.4 8.4 1.8-4.2h4.1"/>`,
};

const STAGE_ICON_MAP = {
  contract: "contract",
  preflight: "shield",
  agent_exec: "bot",
  result: "archive",
  initial: "sparkles",
  static: "layers",
  reference: "compass",
  candidate: "microscope",
  compare: "diff",
  feedback: "loop",
  verify: "shield",
  archive: "archive",
  diagnose: "diagnose",
};

function icon(name, extraClass = "") {
  const body = CTP_ICONS[name] || CTP_ICONS.circle;
  const cls = extraClass ? `icon ${extraClass}` : "icon";
  return `<svg viewBox="0 0 16 16" aria-hidden="true" class="${cls}" fill="none" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
}

function stageIcon(stageId) {
  return icon(STAGE_ICON_MAP[stageId] || "bolt", "stage-ic");
}

function profileIcon(profileId) {
  if (profileId === "local-agent-run-v1") return icon("git");
  if (profileId === "flex-packed16-v6e") return icon("cpu");
  if (profileId === "lloscope-offline-v1") return icon("shield");
  if (profileId === "jax-compat-v1") return icon("plug");
  return icon("flask");
}
