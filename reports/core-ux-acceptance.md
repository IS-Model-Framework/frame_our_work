# Core UX Friction Pass

Test path: `tests/test_core_ux_friction.py::test_first_run_path_explains_mode_contract_and_next_action`

## Acceptance checklist

- [x] Login mode explains the team/local consequence before the user chooses.
- [x] Switching to local mode hides and disables team-only fields and changes the action to `进入本地模式`.
- [x] Home still exposes `新建任务` as the primary entry point.
- [x] New Run shows the three-step path and states that saving a draft does not execute it.
- [x] Contract preview reports when it is generating, ready for review, or failed with a reason.
- [x] Run detail keeps owner, current status, and next action together.
- [x] A blocked/no-winner result states why it stopped and links directly to `查看复测报告`.
- [x] Result detail exposes the artifacts tab and the report view also includes the artifact browser.

## Evidence

- [Login mode](screenshots/core-ux/01-login-mode-local.png)
- [Home](screenshots/core-ux/02-home.png)
- [New Run](screenshots/core-ux/03-new-run.png)
- [Draft context](screenshots/core-ux/04-run-draft-context.png)
- [Blocked result with next action](screenshots/core-ux/05-blocked-result.png)

The focused Playwright path passed with 1 test; the existing startup, login-config, and waiting-state UI checks also passed.
