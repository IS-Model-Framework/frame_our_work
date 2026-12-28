"""Run real 0.7 database upgrade, offline regression and asset reuse in WebView2."""

import argparse
import sqlite3
from pathlib import Path

from run_webview import launch, sync_playwright


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--exe", type=Path)
    p.add_argument("--analysis-model", help="Use an actual configured Claude model for one report")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--source", type=Path, default=Path("artifacts/release-07/flex.db"))
    args = p.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    db = args.out / "work.db"
    assert not db.exists()
    src = sqlite3.connect(args.source.resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(db)
    src.backup(dst)
    src.close()
    dst.close()

    def idle():
        page.locator("body:not([aria-busy])").wait_for(timeout=120000)
        assert not page.locator("#error").is_visible(), page.locator("#error").inner_text()

    def click(name):
        page.get_by_role("button", name=name, exact=True).click()
        idle()

    def shot(name):
        page.screenshot(path=args.out / (name + ".png"), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")

    def narrow(name):
        page.set_viewport_size({"width": 840, "height": 620})
        shot("narrow-" + name)
        page.set_viewport_size({"width": 1380, "height": 900})

    with sync_playwright() as pw:
        with launch(pw, args.exe, db) as page:
            page.locator(".run-row").first.wait_for()
            idle()
            page.locator(".run-row").filter(has_text="两阶段").click()
            idle()
            shot("legacy")
            assert page.locator(".trial-list .trial:not(.header-row)").count() == 5
            page.locator("[data-node=initial]").click()
            assert page.locator("#dialog-title").is_visible()
            click("关闭")
            page.locator("#recent [data-id=work_57eaec450e3d]").click()
            idle()
            shot("flex")
            click("TPU 监控")
            click("读取原件")
            shot("replay")
            assert page.locator(".roof tbody tr").count() == 16
            click("设置")
            shot("settings")
            narrow("settings")
            assert "claude-desktop" in page.locator("#content").inner_text()
            click("新建任务")
            page.wait_for_selector("#create [type=submit]:enabled")
            shot("new")
            narrow("new")
            page.check("[name=profile][value=lloscope-offline-v1]")
            assert not page.locator("[name=diagnose],[name=defaultRoute]").count()
            click("创建合同草稿")
            if args.analysis_model:
                page.locator("[data-node=diagnose]").click()
                page.select_option("[name=stage-route]", label="claude · My Claude")
                page.select_option("[name=stage-route-model]", args.analysis_model)
                click("保存阶段设置")
            shot("draft")
            narrow("draft")
            click("编辑合同")
            page.fill("[name=title]", "LLOScope · 离线样例与指标验收")
            click("保存并重新审阅")
            assert not page.locator("[data-llo]").count()
        with launch(pw, args.exe, db) as page:
            page.locator(".run-row").filter(has_text="离线样例").click()
            idle()
            click("确认并冻结合同")
            click("执行回归")
            click("独立复跑")
            if args.analysis_model:
                click("请求分析")
                assert page.evaluate('ev(current(),"model_call").at(-1).status==="ok"')
            shot("regression")
            click("确认归档")
            assert (
                page.evaluate(
                    "latestAssets().filter(a=>a.source==='automatic' && a.workId===ui.id).length"
                )
                == 3
            )
            click("查看经验库")
            click("Skills · 技能")
            assert ".md" in page.locator(".entry").first.inner_text()
            click("可复用节点")
            shot("library")
            narrow("library")
            click("用于新任务")
            page.fill("[name=title]", "LLOScope · 复用回归门禁")
            click("创建合同草稿")
            click("接入经验节点")
            page.select_option("#extra-node", index=1)
            page.wait_for_selector("#node-stage")
            assert page.input_value("#node-stage") == "candidate"
            click("确认接入草稿")
            assert page.evaluate("specOf(current()).budget.nodeStage") == "candidate"
            click("另存为模板版本")
            shot("templates")
            assert page.input_value("#template-version") == "3"
            click("从模板新建")
            page.fill("[name=title]", "派生模板 · 复用回归")
            click("创建合同草稿")
            assert page.evaluate("graphOf(current()).version") == 3
            click("确认并冻结合同")
            click("执行回归")
            shot("reuse")
            assert page.evaluate("lastCheck(current()).matchesNode")
            page.locator(".sidebar [data-view=home]").click()
            idle()
            shot("home")
            for width in (390, 600, 790, 840):
                page.set_viewport_size({"width": width, "height": 680})
                assert page.locator(".run-row").first.locator("td:visible").count() == 6
                shot("home-" + str(width))
            page.locator(".run-row").filter(has_text="派生模板 · 复用回归").click()
            idle()
            shot("narrow")
            print("PASS:", page.evaluate("lastCheck(current()).success"))
            page.set_viewport_size({"width": 1380, "height": 900})
            click("独立复跑")
            click("确认归档")
            assert (
                page.evaluate(
                    "latestAssets().filter(a=>a.kind==='node' && a.workId===ui.id && a.version===2).length"
                )
                == 1
            )
            assert page.evaluate("specOf(current()).budget.node.version") == 1
            print("Reverified node v2; frozen task retains v1")


if __name__ == "__main__":
    main()
