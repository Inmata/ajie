"""在独立桌面以合成群和本地离线配置走通公告与模型设置。"""
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from ajie.management import Management
from ajie.server import serve
from tests.test_ajie_management import Receiver


def check(label="product"):
    out = Path(".runtime") / label
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as tmp, sync_playwright() as p:
        manager = Management(tmp, backend_factory=Receiver)
        browser = p.chromium.launch(headless=True)
        try:
            manager.action(dict(action="save", revision=manager.state()["revision"],
                                changes={"wechat.account": "wxid_example_bot", "llm.model": "agy-tui/gemini-helium",
                                         "llm.api_key": "local-sample-only", "llm.reasoning_effort": "low",
                                         "llm.base_url": "http://127.0.0.1:3425/v1"},
                                groups=[{"id": "123456@chatroom", "name": "周三放映室", "enabled": True},
                                        {"id": "789012@chatroom", "name": "周末小分队", "enabled": True}]))
            with serve(manager) as service:
                page = browser.new_page(viewport={"width": 1360, "height": 940}, locale="zh-CN", color_scheme="light")
                page.set_default_timeout(4500)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(service.url, wait_until="networkidle")

                def click(text):
                    page.get_by_role("button", name=text, exact=True).click()

                def shot(name):
                    page.evaluate("document.fonts.ready")
                    assert page.evaluate("document.querySelector('main').scrollWidth <= document.querySelector('main').clientWidth+1")
                    page.screenshot(path=out / (name + ".png"), animations="disabled")

                click("群公告")
                editor = page.get_by_label("公告正文")
                example = ("🎉 A 姐 1.0，今天开始试营业！\n\n各位群友好，我是 A 姐。\n"
                           "趁你们没注意，我把自己拆了重装了一遍。记忆还在，熟人还认得，以前欠我的夸奖也没清零。\n\n"
                           "💬 聊天接梗，看看我还会不会突然开始给人上课。\n"
                           "🔎 查资料、看图、改图，看看我能不能弄明白你到底在说哪一张。\n\n"
                           "🎂 1.0 的第一天，谁先来出道题？")
                editor.fill(example)
                expect(page.get_by_role("button", name="列入下次启动")).to_be_enabled()
                shot("announcements")
                target = page.get_by_label("发到哪个群")
                target.select_option("789012@chatroom")
                page.locator(".credits summary").click()
                page.get_by_label("添加插件署名").select_option("idiom_chain")
                expect(page.locator(".preview-text")).to_contain_text("idiom_chain：作者")
                expected_text = page.locator(".preview-text").inner_text()
                click("保存草稿")
                expect(page.get_by_role("button", name="草稿已保存")).to_be_visible()
                assert not manager.store.load()["maintenance"]["announcements"]
                page.reload(wait_until="networkidle")
                click("群公告")
                expect(editor).to_have_value(example)
                expect(target).to_have_value("789012@chatroom")
                expect(page.locator(".preview-text")).to_have_text(expected_text)
                click("列入下次启动")
                expect(page.get_by_role("dialog")).to_contain_text("周末小分队")
                expect(page.get_by_role("dialog")).to_contain_text("idiom_chain：作者")
                click("取消")
                assert not manager.store.load()["maintenance"]["announcements"]
                click("列入下次启动")
                click("确认加入待发")
                expect(page.get_by_text("等待启动", exact=True)).to_be_visible()
                assert manager.action({"action":"notices"})["items"][0]["text"] == expected_text
                page.locator("summary").first.click()
                click("移出待发")
                page.get_by_role("dialog").get_by_role("button", name="移出待发", exact=True).click()
                expect(page.get_by_text("没有匹配的公告")).to_be_visible()
                assert not manager.store.load()["maintenance"]["announcements"]
                click("模型连接")
                shot("models")
                click("联网与看图")
                cap = page.locator('[name="llm.magpie_tools.search_timeout_seconds"]')
                expect(cap).to_have_value("180")
                page.set_viewport_size({"width": 1360, "height": 1300})
                shot("search")
                page.set_viewport_size({"width": 1360, "height": 940})
                cap.fill("128")
                click("保存修改")
                expect(page.get_by_text("设置已保存", exact=True)).to_be_visible()
                llm = manager.store.load()["llm"]
                assert llm["magpie_tools"]["search_timeout_seconds"] == 128
                assert llm["magpie_tools"]["timeout_seconds"] == 45 and llm["chat_timeout_seconds"] == 75
                page.reload(wait_until="networkidle")
                click("模型连接")
                click("联网与看图")
                expect(cap).to_have_value("128")
                seen = set()
                for name in ("对话模型", "超时与用量", "判断模型", "后台学习", "联网与看图"):
                    click(name)
                    seen.update(page.locator('form [name]').evaluate_all("a => a.map(f => f.name)"))
                click("超时与用量")
                wait = page.locator('[name="llm.chat_timeout_seconds"]')
                wait.fill("150")
                limits = page.locator('.tool-timing[aria-live="polite"]')
                expect(limits).to_contain_text("90 秒")
                expect(limits).to_contain_text("110 秒")
                page.locator('[name="llm.reply_timeout_seconds"]').fill("143")
                page.locator('[name="llm.detail_reply_timeout_seconds"]').fill("169")
                expect(limits).to_contain_text("133 秒")
                expect(limits).to_contain_text("150 秒")
                click("保存修改")
                expect(page.get_by_text("设置已保存", exact=True)).to_be_visible()
                saved = manager.store.load()["llm"]
                assert [saved[k] for k in ("reply_timeout_seconds", "detail_reply_timeout_seconds", "chat_timeout_seconds")] == [143,169,150]
                assert saved["magpie_tools"]["search_timeout_seconds"] == 128
                shot("waiting")
                click("联网与看图")
                expected = {k['key'] for k in manager.state()['fields'] if k['group'] == "模型"}
                assert expected <= seen, expected - seen
                page.set_viewport_size({"width": 820, "height": 750})
                shot("search-small")
                page.set_viewport_size({"width": 1360, "height": 940})
                page.emulate_media(color_scheme="dark")
                click("群公告")
                shot("notice-dark")
                click("启动问候")
                page.get_by_role("switch", name="启用启动问候").click()
                page.get_by_label("问候语").fill("回来啦！")
                page.get_by_label("问候的群").select_option("789012@chatroom")
                click("保存问候设置")
                click("保存并启用")
                expect(page.get_by_text("设置已保存", exact=True)).to_be_visible()
                assert manager.store.load()["maintenance"]["startup_greeting"] == {"room":"789012@chatroom","text":"回来啦！"}
                seen.update({"maintenance.announcements", "maintenance.startup_greeting", "notice_draft",
                             "notice_draft_room", "notice_draft_plugins"})
                state = manager.state()
                for item in ("人格与试聊", "媒体资源", "系统设置"):
                    click(item)
                    seen.update(page.locator("main input:visible,main select:visible,main textarea:visible")
                                .evaluate_all("controls => controls.map(el => el.name)"))
                for group in sorted({f["group"] for f in state["fields"]} - {"模型", "媒体", "人格", "群公告"}):
                    page.locator(".vertical-tabs").first.get_by_role("button", name=group, exact=True).click()
                    seen.update(page.locator("main form [name]:visible").evaluate_all("a => a.map(f => f.name)"))
                    if group == "微信":
                        click("检测已登录账号")
                        expect(page.get_by_text("离线模式不连接微信。可以手动填写测试账号。")).to_be_visible()
                        assert manager.state()["account"] == "wxid_example_bot"
                    if group == "定时":
                        start = page.locator('[name="hourly_chat.start_hour"]')
                        saved_hour = start.input_value()
                        start.fill("23")
                        expect(page.get_by_role("alert")).to_contain_text("开始时刻要早于结束时刻")
                        expect(page.get_by_role("button", name="保存修改")).to_be_disabled()
                        start.fill(saved_hour)
                        expect(page.get_by_role("alert")).to_have_count(0)
                        shot("schedule")
                assert set(state["config"]) <= seen, set(state["config"]) - seen
                click("插件中心")
                dialog = page.get_by_role("dialog")
                count = 0
                for plugin in state["plugins"]:
                    fields = {f["key"] for f in plugin["fields"]}
                    if not fields:
                        continue
                    page.locator(".plugin-link").filter(has=page.get_by_text(plugin["title"], exact=True)).click()
                    dialog.get_by_role("button", name="插件参数", exact=True).click()
                    visible = set(dialog.locator("[name]:visible").evaluate_all("a => a.map(f => f.name)"))
                    if "tools" in fields:
                        expect(dialog.get_by_role("spinbutton").first).to_be_visible()
                        visible.add("tools")
                    if "member_names" in fields:
                        expect(dialog.locator("#idiom-room")).to_be_visible()
                        visible.add("member_names")
                    if "sender_scope" in fields:
                        dialog.get_by_role("button", name="适用群聊", exact=True).click()
                        scope = dialog.locator('[name="sender_scope"]')
                        prior = scope.input_value()
                        scope.select_option("指定成员")
                        expect(dialog.locator('[name="sender_ids"]')).to_be_visible()
                        scope.select_option(prior)
                        visible.update({"sender_scope","sender_ids"})
                    assert fields <= visible, (plugin["name"], fields-visible)
                    count += len(fields)
                    dialog.get_by_role("button", name="关闭窗口", exact=True).click()
                assert not errors, errors
                print(f"群公告、署名、启动问候与独立联网时限通过。"
                      f"界面覆盖 {len(state['config'])} 项全局设置（含 {len(expected)} 项模型设置）和 {count} 项插件参数。")
        finally:
            browser.close()
            manager.close()
