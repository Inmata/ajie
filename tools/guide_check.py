"""使用合成账号和环回模型检查完整首次使用流程，须运行于隔离桌面。"""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from ajie.management import Management
from ajie.server import serve
from tests.test_ajie_management import Receiver
from tests.test_model_setup import ModelService


def check(label="guide"):
    out = Path(".runtime") / label
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as folder, sync_playwright() as p, \
            closing(Management(folder, backend_factory=Receiver)) as manager, \
            ThreadingHTTPServer(("127.0.0.1", 0), ModelService) as server:
        server.status, server.pause, server.requests = 200, None, []
        server.body = json.dumps({"data": [{"id": "example/chat"}]}).encode()
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        browser = p.chromium.launch(headless=True)
        try:
            with serve(manager) as service:
                size = {"width": 1320, "height": 840}
                page = browser.new_page(viewport=size, locale="zh-CN", color_scheme="light")
                errors = []
                actions = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("request", lambda req: actions.append(req.post_data_json["action"])
                        if req.url.endswith("/action") and req.method == "POST" else None)
                page.set_default_timeout(4500)

                def click(text):
                    page.get_by_role("button", name=text, exact=True).click()

                def shot(name):
                    page.evaluate("document.fonts.ready")
                    assert page.evaluate("""() => {
                        const root = document.querySelector("main")
                        return root.scrollWidth <= root.clientWidth + 1 && document.body.scrollWidth <= innerWidth + 1
                    }"""), name
                    page.screenshot(path=out / (name + ".png"), animations="disabled")

                page.goto(service.url, wait_until="networkidle")
                shot("welcome")
                page.set_viewport_size({"width": 390, "height": 800})
                shot("welcome-mobile")
                page.set_viewport_size(size)
                click("认识一下")
                expect(page.locator('[name="persona.name"]')).to_be_visible()
                shot("profile")
                page.locator('[name="persona.name"]').fill("栗子")
                click("保存并继续")
                page.locator('[name="llm.base_url"]').wait_for()
                page.reload(wait_until="networkidle")
                assert manager.state()["guide"] == "model"
                expect(page.locator('[name="llm.model"]')).to_have_value("")
                click("稍后设置")
                expect(page.get_by_text("预写示例 · 未调用模型")).to_be_visible()
                assert not server.requests
                click("连接模型后试聊")
                page.get_by_label("服务商").select_option("https://api.deepseek.com")
                expect(page.locator('[name="llm.base_url"]')).to_have_value("https://api.deepseek.com")
                shot("connect")
                page.get_by_label("服务商").select_option("")
                page.locator('[name="llm.base_url"]').fill(f"http://127.0.0.1:{server.server_port}/v1")
                page.locator('[name="llm.api_key"]').fill("sample-key-for-local-test")
                click("保存并获取模型列表")
                select = page.get_by_label("选择服务端模型")
                select.select_option("example/chat")
                click("保存并继续")
                expect(page.get_by_label("试聊内容")).to_be_visible()
                assert [(req[0], req[1]) for req in server.requests] == [("GET", "/v1/models")]
                answer = "我先占个靠窗的位置。你带了什么好吃的？"
                server.body = json.dumps({"choices": [{"message": {"role": "assistant", "content": answer}}]}).encode()
                page.get_by_label("试聊内容").fill("栗子，咱们去春游吧")
                click("发送")
                expect(page.get_by_text(answer, exact=True)).to_be_visible()
                assert "栗子" in server.payload["messages"][0]["content"]
                assert server.payload["model"] == "example/chat" and len(server.requests) == 2
                shot("trial")
                click("继续")
                assert "inspect_accounts" not in actions
                click("检测已登录账号")
                expect(page.get_by_text("离线模式不连接微信。可以手动填写测试账号。")).to_be_visible()
                page.locator('[name="wechat.account"]').fill("wxid_guide_bot")
                page.locator('[name="room-id"]').fill("群名")
                page.locator('[name="room-name"]').fill("周三放映室")
                click("保存并继续")
                expect(page.get_by_role("alert")).to_contain_text("请输入数字")
                assert not manager.state()["account"] and not manager.state()["groups"]
                page.locator('[name="room-id"]').fill("789123")
                expect(page.get_by_text("添加 789123@chatroom")).to_be_visible()
                expect(page.get_by_role("alert")).to_have_count(0)
                page.set_viewport_size({"width": 390, "height": 800})
                shot("wechat-mobile")
                page.set_viewport_size(size)
                click("保存并继续")
                expect(page.get_by_role("button", name="完成并进入管理台")).to_be_visible()
                shot("ready")
                click("完成并进入管理台")
                page.locator(".sidebar").wait_for()
                page.reload(wait_until="networkidle")
                expect(page.get_by_role("heading", name="运行概览", exact=True)).to_be_visible()
                state = manager.state()
                assert state["guide"] == "home" and not state["running"] and not state["connected"]
                assert state["account"] == "wxid_guide_bot" and not state["config"]["members.history_enabled"]
                assert [(g["id"], g["enabled"], g["images"]) for g in state["groups"]] == [("789123@chatroom", True, False)]
                assert not set(actions) & {"start", "restart", "reconnect"}
                assert actions.count("inspect_accounts") == 1
                click("系统设置")
                click("重新打开初次设置")
                click("先看看管理台")
                expect(page.get_by_role("heading", name="运行概览", exact=True)).to_be_visible()
                assert not errors, errors
                print("初次设置、断点继续、无密钥示例、环回选模与试聊、手填账号和群、完成后保留停机通过")
        finally:
            browser.close()
            server.shutdown()
            thread.join()
