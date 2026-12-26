"""用隔离浏览器验证正式构建和真实本机服务。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright

from ajie.management import Management
from ajie.server import serve


def forbidden():
    raise AssertionError("界面测试不得连接微信")


def sample_events():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from unittest.mock import patch
    from wxbot_framework.diagnostics.dashboard import summarize

    now = datetime(2026, 12, 26, 16, 40, tzinfo=ZoneInfo("Asia/Shanghai"))
    rows = []
    for hour, count in enumerate((11, 8, 15, 9, 8, 12, 20, 18, 6, 2, 0, 0, 0, 1, 2, 6, 11, 17, 24, 13, 15, 8, 9, 14)):
        for n in range(count):
            utc = int((now - timedelta(hours=23-hour, minutes=2*(count-n))).timestamp() * 1e9)
            root = f"sample-{hour}-{n}"
            room = "120010@chatroom"
            mentioned = n % 3 == 0
            rows.append((utc, 0, root, "ingress.received", room, dict(mentioned=mentioned)))
            if mentioned:
                elapsed = (3700 + 37 * hour + 302 * n) * 1_000_000
                fields = dict(status="returned", input_tokens=14100+n, output_tokens=112)
                rows.append((utc + elapsed, elapsed, root, "model.attempt", room, fields))
                if hour == 23 and n == 9:
                    rows.append((utc + elapsed, elapsed, root, "writer.failed", room, dict(reason="timeout")))
                else:
                    fields = dict(role="answer", status="backend_submit_only", boundary_ns=elapsed)
                    rows.append((utc + elapsed, elapsed, root, "delivery.attempt", room, fields))
    metrics, tasks = summarize(rows, {"group_names": {room: "周三放映室"}}, now)
    metrics["notice"] = ""
    return patch("ajie.management.overview", return_value=(metrics, tasks))


def check(label="screens", review=None, photo=None):
    folder = Path.cwd() / ".runtime" / label
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temp, sync_playwright() as browser_api:
        app = Management(temp, backend_factory=forbidden)
        browser = browser_api.chromium.launch(headless=True)
        try:
            with serve(app) as service:
                page = browser.new_page(viewport={"width": 1280, "height": 840}, locale="zh-CN", color_scheme="light",
                                        device_scale_factor=1.5)
                problems = []
                page.on("pageerror", lambda error: problems.append(str(error)))
                page.on("console", lambda entry: problems.append(entry.text) if entry.type == "error" else None)
                page.on("response", lambda res: problems.append((res.status, res.url.split("#")[0])) if res.status >= 400 else None)
                page.set_default_timeout(6000)
                def picture(name):
                    page.evaluate("document.fonts.ready")
                    if not page.locator("main").inner_text().strip():
                        raise AssertionError(f"{name} 未显示正文，浏览器错误 {problems}")
                    page.screenshot(path=str(folder / (name + ".png")), animations="disabled")
                    doc = page.evaluate("""() => [document.documentElement, document.querySelector('main')]
                        .map(el => el.scrollWidth - el.clientWidth)""")
                    assert max(doc) <= 1, (name, doc)

                page.goto(service.url, wait_until="networkidle")
                picture("setup")
                for family, sample in [("Noto Sans SC Variable", "本机"), ("DM Sans Variable", "Ajie")]:
                    assert page.evaluate("""async ([family, sample]) =>
                        (await document.fonts.load('500 15px "' + family + '"', sample)).length > 0
                    """, [family, sample]), family
                assert not page.url.partition("#")[2]
                page.get_by_text("先看看管理台", exact=True).click()
                picture("home")
                if photo:
                    from base64 import b64encode
                    from ajie.assets import set_avatar
                    set_avatar(app.directory, "data:image/png;base64," + b64encode(Path(photo).read_bytes()).decode())
                app.action({"action":"save","revision":app.state()["revision"],
                            "changes":{"wechat.account":"wxid_example_bot","wechat.owner":"wxid_example_owner",
                                       "members.history_enabled":True, "llm.base_url":"http://127.0.0.1:1/v1",
                                       "llm.api_key":"test-only"},
                            "groups":[{"id":"120010@chatroom","name":"周三放映室","enabled":True},
                                      {"id":"220020@chatroom","name":"周末一起去看展","enabled":False}]})
                page.reload(wait_until="networkidle")
                expect(page.get_by_role("button", name="试聊", exact=True)).to_be_visible()
                expect(page.get_by_text("今日收发", exact=True)).to_be_visible()
                picture("dashboard")
                with sample_events():
                    page.reload(wait_until="networkidle")
                    expect(page.locator(".bars button")).to_have_count(24)
                    expect(page.locator(".tasks .task-row")).to_have_count(5)
                    picture("activity")
                    page.locator(".bars button").first.focus()
                    page.keyboard.press("ArrowRight")
                    expect(page.locator(".bars button").nth(1)).to_be_focused()
                    page.set_viewport_size({"width":390,"height":844})
                    picture("activity-mobile")
                    page.set_viewport_size({"width":1280,"height":840})
                page.reload(wait_until="networkidle")
                for title, name in [("群与成员","rooms"),("人格与试聊","persona"),("模型连接","models"),
                                    ("插件中心","plugins"),("群聊记忆","memory"),("媒体资源","media"),
                                    ("任务与诊断","tasks"),("系统设置","settings")]:
                    page.get_by_text(title, exact=True).first.click()
                    picture(name)
                if review:
                    page.get_by_text("匿名评审", exact=True).first.click()
                    page.get_by_label("读取评审包").set_input_files(review)
                    first = page.get_by_role("button", name="A 更好", exact=True)
                    first.click()
                    expect(first).to_have_attribute("aria-pressed", "true")
                    picture("review")
                    with page.expect_download() as download:
                        page.get_by_role("button", name="导出进度").first.click()
                    votes = Path(temp) / "votes.json"
                    download.value.save_as(votes)
                    page.get_by_role("button", name="撤销选择").click()
                    expect(first).to_have_attribute("aria-pressed", "false")
                    page.get_by_label("读取投票进度").set_input_files(votes)
                    page.get_by_role("button", name="替换进度", exact=True).click()
                    expect(first).to_have_attribute("aria-pressed", "true")
                    page.get_by_role("button", name="下一道待评").click()
                    expect(first).to_have_attribute("aria-pressed", "false")
                    print("匿名评审包载入、投票、导出、撤销、恢复、跳转通过")
                page.set_viewport_size({"width":880,"height":620})
                page.get_by_text("插件中心", exact=True).first.click()
                picture("small")
                switch = page.get_by_role("switch", name="启用联网搜索")
                expect(switch).not_to_be_checked()
                switch.click()
                expect(switch).to_be_checked()
                assert app.store.load()["plugins"]["web_search"]["enabled"]
                page.get_by_text("联网搜索", exact=True).first.click()
                expect(page.get_by_role("dialog")).to_be_visible()
                picture("plugin-detail")
                page.keyboard.press("Escape")
                switch.click()
                expect(switch).not_to_be_checked()
                assert not app.store.load()["plugins"]["web_search"]["enabled"]
                page.get_by_role("button", name="切换到浅色").click()
                page.get_by_role("button", name="切换到深色").click()
                expect(page.get_by_role("button", name="切换到跟随系统")).to_be_visible()
                page.reload(wait_until="networkidle")
                expect(page.get_by_role("button", name="切换到跟随系统")).to_be_visible()
                assert app.state()["theme"] == "dark"
                page.get_by_text("插件中心", exact=True).first.click()
                page.emulate_media(color_scheme="dark")
                picture("dark")
                page.set_viewport_size({"width":390,"height":844})
                picture("mobile")
                app.action({"action":"save","revision":app.state()["revision"],"changes":{},
                            "groups":[{"id":f"{120010+i}@chatroom","name":"周三放映室" * 9 + str(i),
                                       "enabled":i < 30} for i in range(60)]})
                page.set_viewport_size({"width":880,"height":620})
                page.reload(wait_until="networkidle")
                page.get_by_text("群与成员", exact=True).first.click()
                expect(page.locator(".room-item")).to_have_count(60)
                assert page.locator(".room-list").bounding_box()["y"] < 300
                picture("long-list")
                assert not problems, problems
                print("管理台全部导航、插件开关与详情、3 种尺寸及主题持久化通过")
        finally:
            browser.close()
            app.close()
