"""用隔离浏览器验证正式构建和真实本机服务。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright

from ajie.management import Management
from ajie.server import serve


def forbidden():
    raise AssertionError("界面测试不得连接微信")


def check(label="screens", review=None):
    folder = Path.cwd() / ".runtime" / label
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temp, sync_playwright() as browser_api:
        app = Management(temp, backend_factory=forbidden)
        browser = browser_api.chromium.launch(headless=True)
        try:
            with serve(app) as service:
                page = browser.new_page(viewport={"width": 1280, "height": 840}, locale="zh-CN", color_scheme="light")
                problems = []
                page.on("pageerror", lambda error: problems.append(str(error)))
                page.on("console", lambda entry: problems.append(entry.text) if entry.type == "error" else None)
                page.on("response", lambda res: problems.append((res.status, res.url.split("#")[0])) if res.status >= 400 else None)
                page.set_default_timeout(6000)
                def picture(name):
                    if not page.locator("main").inner_text().strip():
                        raise AssertionError(f"{name} 未显示正文，浏览器错误 {problems}")
                    page.screenshot(path=str(folder / (name + ".png")), animations="disabled")
                    doc = page.evaluate("() => [document.documentElement.scrollWidth,window.innerWidth]")
                    assert doc[0] <= doc[1], (name, doc)

                page.goto(service.url, wait_until="networkidle")
                picture("setup")
                assert not page.url.partition("#")[2]
                page.get_by_text("先看看管理台", exact=True).click()
                picture("home")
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
                assert not problems, problems
                print("管理台全部导航、插件开关与详情、3 种尺寸及主题持久化通过")
        finally:
            browser.close()
            app.close()
