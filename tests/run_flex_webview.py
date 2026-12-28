"""Opt-in WebView verification with a local Flex checkout, actual XPlane, and optional online models."""

import argparse
import json
import tempfile
from pathlib import Path

from run_webview import launch, sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--models", nargs=2)
    parser.add_argument("--db", type=Path, help="Retain this acceptance run in a new database")
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="Create an isolated local worktree, never submit a TPU job",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.db and args.db.exists():
        parser.error("--db must point to a new file")
    out = args.out
    out.mkdir(exist_ok=True, parents=True)
    with (
        tempfile.TemporaryDirectory() as folder,
        sync_playwright() as pw,
        launch(pw, args.exe, args.db or Path(folder) / "test.db") as page,
    ):
        page.set_default_timeout(15000)

        def idle():
            page.locator("body:not([aria-busy])").wait_for(timeout=135000)

        def click(label):
            page.get_by_role("button", name=label, exact=True).click()
            idle()
            assert not page.locator("#error").is_visible(), page.locator("#error").inner_text()

        def shot(name):
            page.screenshot(path=out / (name + ".png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        page.locator(".work-group").first.wait_for()
        click("设置")
        assert not page.locator("[data-action=add-api],[data-action=account]").count()
        shot("models")
        click("新建任务")
        assert page.locator("[name=budget]").input_value() == "3"

        def select_model(stage, model):
            i = page.evaluate(
                "m => ui.providers.findIndex(p=>p.agent==='codex' && p.models.includes(m))", model
            )
            assert i >= 0
            page.select_option(f"[name={stage}]", str(i))
            page.select_option(f"[name={stage}-model]", model)

        if args.models:
            select_model("defaultRoute", args.models[0])
        assert not page.locator("[name=feedback]").count()
        page.wait_for_selector("#create [type=submit]:enabled")
        preview = json.loads(page.inner_text("#preview"))
        shot("flex")
        click("创建合同草稿")
        assert page.evaluate("specOf(current())") == preview
        shot("contract")
        page.locator("[data-node=feedback]").click()
        before = page.inner_text("#stage-rule")
        page.select_option("#stage-version", "1")
        assert before != page.inner_text("#stage-rule")
        page.select_option("#skill-ref", "q-minor@1")
        assert page.locator("[name=stage-route-effort]").is_visible()
        shot("stage")
        if args.models:
            page.uncheck("#inherit")
            select_model("stage-route", args.models[1])
        click("保存阶段设置")
        assert page.evaluate("current().draft.spec.choices.feedback") == "q-minor@1"
        if args.models:
            assert page.evaluate("specOf(current()).budget.models.feedback.model") == args.models[1]
        click("确认并冻结合同")
        click("TPU 监控")
        click("读取原件")
        assert page.locator(".roof tbody tr").count() == 16
        shot("roofline")
        click("工作图与实验")
        assert "perf/flex" in page.locator(".draft-strip").inner_text()
        if args.prepare:
            if not args.models:
                page.select_option("#heads", "12")
            click("准备试验")
            shot("prepared")
            if args.models:
                assert args.models[0] in page.locator(".stage[data-node=initial]").inner_text()

                shot("flex-usage")

            click("提交 TPU 作业")
            click("取消")
            assert page.get_by_role("button", name="提交 TPU 作业").is_visible()
            click("导出运行记录")
            data = json.loads(page.locator("#snapshot").input_value())
            click("关闭")
            (out / "prepared.json").write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8"
            )
        print("Flex desktop checks passed")


if __name__ == "__main__":
    main()
