"""在独立测试桌面通过合成群聊，核对浏览器中的单条追踪和隔离回放。"""
from datetime import datetime, timedelta
from pathlib import Path
import time

from playwright.sync_api import expect, sync_playwright

from ajie.server import serve
from tests.test_ajie_management import BOT, ROOM, ManagementTest
from wxbot_framework import diagnostics


def _seed(host):
    host.setUp()
    host.configure(history=True)
    host.target.picks = dict(scope="other", history="none", public="no", correction="no", available_source="given")
    host.save({"logs.capture_scene": True})
    host.start()
    deadline = time.monotonic() + 5
    while not diagnostics.scope_ref(BOT, ROOM):
        if time.monotonic() >= deadline:
            raise RuntimeError("合成群未获得诊断授权")
        time.sleep(0.01)
    host.receiver.receive("盒子里仨，袋子里也仨，一共几个？", sequence=26)
    if not host.receiver.sent.wait(5):
        raise RuntimeError("合成群未收到答复")
    host.api({"action": "stop"})


def check(tag="trace-check", assets=None):
    folder = Path(".runtime") / tag
    folder.mkdir(parents=True, exist_ok=True)
    host = ManagementTest()
    try:
        _seed(host)
        with serve(host.m, assets=assets) as service, sync_playwright() as api:
            browser = api.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 950}, locale="zh-CN", color_scheme="light")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("response", lambda r: errors.append(str(r.status)) if r.status >= 400 else None)
            page.set_default_timeout(6000)
            button = lambda name: page.get_by_role("button", name=name, exact=True)
            tabs = page.locator('[aria-label="追踪视图"] button')

            def shot(name):
                notice = button("关闭提示")
                if notice.is_visible():
                    notice.click()
                page.evaluate("document.fonts.ready")
                page.screenshot(path=folder / (name + ".png"), animations="disabled")
                if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
                    raise AssertionError("界面超宽：" + name)

            try:
                page.goto(service.url, wait_until="networkidle")
                page.locator(".task-trace").first.click()
                expect(page.locator(".node").first).to_be_visible()
                shot("overview")
                page.locator(".node").filter(has_text="生成答复").first.click()
                expect(page.locator(".inspector")).to_contain_text("生成答复")
                tabs.nth(1).click()
                expect(page.locator(".node[aria-pressed=true]")).to_contain_text("生成答复")
                shot("timeline")
                tabs.nth(2).click()
                expect(page.get_by_text("一共六个。", exact=True)).to_have_count(0)
                button("查看本机原文").click()
                expect(page.locator(".scene")).to_contain_text("一共六个。")
                shot("scene")
                button("隐藏原文").click()
                expect(page.locator(".scene")).not_to_contain_text("一共六个。")
                button("优秀").click()
                expect(button("已冻结")).to_be_visible()
                button("添加待办").click()
                page.locator("#trace-note").fill("保留这次简短的回答")
                button("保存待办").click()
                expect(button("完成待办")).to_be_visible()
                button("隔离回放").click()
                expect(button("关闭对比")).to_be_visible()
                expect(page.get_by_text("当前提问（固定）", exact=True)).to_be_visible()
                expect(page.get_by_text("取材意图（应用权限前）", exact=True)).to_be_visible()
                expect(page.get_by_text("取材判断缺少", exact=False)).to_have_count(0)
                shot("replay")
                button("关闭对比").click()
                receipt = datetime.fromisoformat(page.locator(".backend time").first.get_attribute("datetime"))
                sent = receipt.replace(tzinfo=None, microsecond=0) - timedelta(seconds=1)
                button("登记微信时间").click()
                page.locator('input[name="sent"]').fill(sent.isoformat())
                page.locator('input[name="first"]').fill((sent + timedelta(seconds=5)).isoformat())
                button("保存微信记录").click()
                expect(button("修改记录")).to_be_visible()
                button("定位微信实收首答").click()
                expect(page.locator(".node[aria-pressed=true]")).to_contain_text("微信收到首答")
                expect(page.locator(".inspector")).to_contain_text("5 秒")
                shot("received")
                tabs.nth(1).click()
                expect(page.locator(".node[aria-pressed=true] .wechat-time")).to_be_visible()
                button("定位后台首答确认").click()
                expect(page.locator(".node[aria-pressed=true] .wechat-time")).to_have_count(0)
                shot("submitted")
                button("脱敏导出").click()
                expect(page.get_by_text("已导出本条脱敏诊断", exact=False).first).to_be_visible()
                assert len(list((host.temp / "instance/diagnostics").glob("Ajie-Trace-*.zip"))) == 1
                tabs.nth(0).click()
                for name, w, h in (("compact", 880, 620), ("phone", 390, 844)):
                    page.set_viewport_size({"width": w, "height": h})
                    page.evaluate("window.scrollTo(0,0)")
                    shot(name)
                page.set_viewport_size({"width": 1440, "height": 950})
                button("返回回复目录").click()
                expect(page.locator(".trace-day").first).to_be_visible()
                shot("catalog")
                day = page.get_by_label("回复日期", exact=True)
                received_day = page.locator(".day-heading h2").first.inner_text()
                day.fill("2000-08-31")
                expect(page.get_by_text("当前范围没有匹配的回复", exact=True)).to_be_visible()
                day.fill(received_day)
                expect(page.locator(".trace-day")).to_have_count(1)
                expect(page.locator(".snippet")).to_have_count(0)
                button("临时显示问答").click()
                snippets = page.locator(".snippets")
                expect(snippets).to_contain_text("盒子里仨")
                expect(snippets).to_contain_text("一共六个。")
                search = page.locator('.catalog input[type="search"]')
                search.fill("袋子")
                expect(page.locator(".entry")).to_have_count(1)
                for name, w, h in (("excerpt", 1440, 950), ("list-compact", 880, 620), ("list-phone", 390, 844)):
                    page.set_viewport_size({"width": w, "height": h})
                    shot(name)
                button("隐藏问答").click()
                expect(search).to_have_value("")
                expect(snippets).to_have_count(0)
                button("已保存").click()
                expect(page.get_by_label("保存分类")).to_be_visible()
                button("回放评测集（1）").click()
                expect(page.get_by_text("0 条有变化", exact=True)).to_be_visible()
                expect(page.get_by_text("0 条无法比较", exact=True)).to_be_visible()
                expect(page.locator("dialog")).not_to_contain_text("一共六个。")
                shot("batch")
                button("关闭评测").click()
                button("临时显示问答").click()
                expect(snippets).to_contain_text("一共六个。")
                page.locator(".entry").first.click()
                expect(page.locator(".node").first).to_be_visible()
                button("返回回复目录").click()
                expect(button("临时显示问答")).to_be_visible()
                expect(snippets).to_have_count(0)
                assert not errors, errors
                print("真实入口、三视图、标注、待办、回放、收件登记、单条导出和窄屏均已通过")
            except Exception:
                page.screenshot(path=folder / "failure.png", animations="disabled")
                print("页面错误", errors)
                raise
            finally:
                browser.close()
    finally:
        host.doCleanups()
