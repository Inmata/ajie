"""用隔离浏览器验证正式构建和真实本机服务。"""
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from playwright.sync_api import expect, sync_playwright

from ajie.management import Management
from ajie.server import serve
from tests.test_ajie_management import Receiver
from wxbot_framework.authorization import LOCAL_EDITOR

ROOM = "120010@chatroom"
OTHER = "220020@chatroom"
DESKTOP = {"width": 1280, "height": 840}
SMALL = {"width": 880, "height": 620}
PHONE = {"width": 390, "height": 844}


def seed_members(app):
    names = {"wxid_example_lan": "小岚", "wxid_example_qiao": "阿桥", "wxid_example_mi": "米粒"}
    for wxid, name in names.items():
        target = app.action(dict(action="person", room=ROOM, op="bind", wxid=wxid, name=name))["id"]
        if name == "小岚":
            app.action(dict(action="person", room=ROOM, op="friend", id=target))
            app.action(dict(action="person", room=ROOM, op="alias", id=target, alias="+放映员"))
        with app.runtime.knowledge(ROOM) as kb:
            if name == "阿桥":
                kb.add_memory(ROOM, target, "日常", "人工确认", "负责每周三的放映排期", LOCAL_EDITOR)
            elif name == "米粒":
                kb.add_memory(ROOM, target, "喜好", "人工确认", "看电影时喜欢坐最后一排", LOCAL_EDITOR)
    with app.runtime.knowledge(ROOM) as kb:
        kb.members.sync_room_directory(ROOM, names)


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def dismiss_notice(page):
    close = button(page, "关闭提示")
    if close.is_visible():
        close.click()


def preset_check(page, app, picture):
    saved = app.store.load()["persona"]
    name = page.get_by_label("名字", exact=True)
    name.fill("云尾")
    page.get_by_label("人格设定", exact=True).fill("喜欢讲笑话，也爱聊电影。")
    button(page, "本机预设").click()
    page.get_by_placeholder("预设名称", exact=True).fill("一起看电影")
    button(page, "存为预设").click()
    expect(button(page, "放入草稿")).to_be_enabled()
    picture("presets")
    button(page, "关闭窗口").click()
    expect(button(page, "保存修改")).to_be_enabled()
    button(page, "撤销修改").click()
    button(page, "放弃修改").click()
    expect(name).to_have_value(saved["name"])
    button(page, "本机预设").click()
    button(page, "放入草稿").click()
    expect(name).to_have_value("云尾")
    expect(page.get_by_text("正在试用草稿", exact=False)).to_be_visible()
    assert app.store.load()["persona"] == saved
    button(page, "撤销修改").click()
    button(page, "放弃修改").click()
    button(page, "本机预设").click()
    button(page, "删除预设 一起看电影").click()
    button(page, "删除预设").click()
    expect(page.get_by_text("还没有本机预设。")).to_be_visible()
    button(page, "关闭窗口").click()
    dismiss_notice(page)
    print("预设保存、撤销、重新载入和删除保持当前人格不变")


def room_voice_check(page, app, picture):
    voice = page.get_by_label("本群音色", exact=True)
    save = button(page, "保存群音色")
    expect(voice).to_have_value("")
    expect(page.locator(".member-row")).to_have_count(3)
    expect(page.get_by_text("放映员", exact=False)).to_be_visible()
    expect(page.locator(".room-voice")).to_contain_text("继承全局默认")
    picture("rooms")
    voice.select_option("炫神")
    save.click()
    expect(page.locator(".room-voice")).to_contain_text("本群覆盖")
    assert app.action(dict(action="room_voice", room=ROOM))["override"] == "炫神"
    dismiss_notice(page)
    page.set_viewport_size(SMALL)
    picture("rooms-small")
    page.set_viewport_size(PHONE)
    voice.evaluate("el => el.closest('section').scrollIntoView({block:'start'})")
    picture("rooms-mobile")
    voice.select_option("")
    save.click()
    expect(page.locator(".room-voice")).to_contain_text("继承全局默认")
    expect(save).to_be_disabled()
    assert app.action(dict(action="room_voice", room=ROOM))["override"] is None
    page.set_viewport_size(DESKTOP)
    print("成员列表、群音色覆盖、恢复全局默认与本机读回通过")


def room_options_check(page, app, picture):
    def saved():
        plugin = next(item for item in app.state()["plugins"] if item["name"] == "repeat")
        return plugin["room_overrides"]

    page.get_by_text("自动加一", exact=True).first.click()
    detail = page.get_by_role("dialog")
    button(detail, "分群参数").click()
    panel = detail.locator(".room-options")
    value = panel.get_by_role("spinbutton", name="群聊停顿秒数")
    group = panel.get_by_label("选择群聊")
    expect(group).to_have_value(ROOM)
    expect(value).to_have_value("")
    expect(value).to_have_attribute("placeholder", "3")
    value.fill("5")
    group.select_option(OTHER)
    expect(value).to_be_disabled()
    expect(value).to_have_value("")
    group.select_option(ROOM)
    expect(value).to_have_value("5")
    button(detail, "保存修改").click()
    expect(button(detail, "完成")).to_be_visible()
    assert saved() == {ROOM: {"quiet_seconds": 5}}
    expect(value).to_have_value("5")
    expect(detail.locator(".notice[role=status]")).to_be_visible()
    picture("room-options-saved")
    dismiss_notice(page)
    expect(panel.get_by_text("跟随全局 24", exact=True)).to_be_in_viewport()
    picture("room-options")
    page.set_viewport_size(PHONE)
    value.scroll_into_view_if_needed()
    picture("room-options-mobile")
    value.fill("")
    expect(panel).to_contain_text("跟随全局 3")
    button(detail, "保存修改").click()
    expect(button(detail, "完成")).to_be_visible()
    assert saved() == {}
    expect(value).to_have_value("")
    expect(value).to_have_attribute("placeholder", "3")
    button(detail, "完成").click()
    page.set_viewport_size(DESKTOP)
    print("分群参数数字覆盖、跨群草稿与停用限制、清空恢复全局继承通过")


def member_scope_check(page, app, picture):
    page.get_by_text("群聊总结", exact=True).first.click()
    detail = page.get_by_role("dialog")
    button(detail, "适用群聊").click()
    detail.get_by_label("可用成员", exact=True).select_option(label="指定成员")
    expect(button(detail, "保存修改")).to_be_disabled()
    detail.get_by_label("从本机群档案选人").select_option(ROOM)
    user = detail.locator(".bound-people label", has_text="小岚").get_by_role("checkbox")
    user.check()
    expect(detail.get_by_label("成员微信 ID", exact=True)).to_have_value("wxid_example_lan")
    page.set_viewport_size(PHONE)
    user.scroll_into_view_if_needed()
    expect(detail.locator(".notice")).to_have_count(0)
    picture("plugin-members")
    button(detail, "保存修改").click()
    expect(button(detail, "完成")).to_be_visible()
    settings = app.store.load()["plugins"]["chat_summary"]
    assert (settings["sender_scope"], settings["sender_ids"]) == ("指定成员", ["wxid_example_lan"])
    button(detail, "完成").click()
    page.set_viewport_size(DESKTOP)
    print("成员选择、名单写入和小屏显示通过")


def draft_check(page, app, receiver, picture):
    def start():
        button(page, "运行概览").click()
        button(page, "启动离线服务").click()
        expect(button(page, "停止")).to_be_visible()
        assert app.state()["running"] and receiver.connected.wait(3)
        dismiss_notice(page)

    start()
    button(page, "系统设置").click()
    button(page, "微信").click()
    owner = page.get_by_label("维护者微信 ID", exact=True)
    button(page, "维护者微信 ID恢复默认值").click()
    expect(owner).to_have_value("")
    assert app.state()["config"]["wechat.owner"] == "wxid_example_owner"
    owner.fill("wxid_example_editor")
    save = button(page, "保存修改")
    expect(save).to_be_disabled()
    expect(page.get_by_text("草稿会保留", exact=False)).to_be_visible()
    picture("stop-draft")
    button(page, "停止").click()
    button(page.get_by_role("dialog"), "取消").click()
    expect(owner).to_have_value("wxid_example_editor")
    expect(save).to_be_disabled()
    assert app.state()["running"]
    page.set_viewport_size(SMALL)
    button(page, "停止").click()
    button(page.get_by_role("dialog"), "停止运行").click()
    expect(save).to_be_enabled()
    expect(owner).to_have_value("wxid_example_editor")
    assert not app.state()["running"]
    assert app.state()["config"]["wechat.owner"] == "wxid_example_owner"
    save.click()
    expect(save).to_be_disabled()
    expect(page.get_by_text("有未保存的修改", exact=True)).to_have_count(0)
    assert app.state()["config"]["wechat.owner"] == "wxid_example_editor"
    button(page, "修改记录").click()
    expect(page.get_by_text("维护者微信 ID", exact=True).first).to_be_visible()
    assert "wxid_example_editor" not in page.locator("main").inner_text()
    picture("setting-history")
    page.get_by_label("查找设置项或插件").fill("维护者")
    expect(page.get_by_text("维护者微信 ID", exact=True).first).to_be_visible()
    start()
    button(page, "群与成员").click()
    page.get_by_text("周末一起去看展", exact=True).first.click()
    button(page, "编辑群聊").click()
    form = page.get_by_role("dialog", name="编辑群聊")
    form.get_by_label("群名称").fill("周末一起去看展 · 春季场")
    form.get_by_role("switch", name="启用此群").check()
    form.get_by_role("switch", name="接收群图片").uncheck()
    save = button(form, "保存群聊")
    expect(save).to_be_disabled()
    page.set_viewport_size(PHONE)
    picture("room-stop-mobile")
    button(form, "停止").click()
    button(page.get_by_role("dialog", name="停止运行？"), "停止运行").click()
    expect(save).to_be_enabled()
    expect(form.get_by_label("群名称")).to_have_value("周末一起去看展 · 春季场")
    save.click()
    expect(form).to_have_count(0)
    group = next(g for g in app.state()["groups"] if g["id"] == OTHER)
    assert group["enabled"] and not group["images"] and group["name"] == "周末一起去看展 · 春季场"
    assert not receiver.messages and not app.state()["running"]
    page.set_viewport_size(DESKTOP)
    print("账号和群聊两种停机草稿、取消停止、确认停止后继续保存与小屏检查通过")


def sample_events():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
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


def long_plugin_check(page, app, picture):
    description = ("周三放映室的排片助手。群成员可以登记新片、补充片长和场地，发起多人投票，"
                   "按场次统计可参加的成员，并在放映前再次确认时间。可按群设置影片类型、日历和提醒间隔。")
    with TemporaryDirectory(dir=app.directory.parent) as temp:
        source = Path(temp) / "movie_calendar"
        source.mkdir()
        manifest = {"name": source.name, "description": description}
        (source / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        (source / "__init__.py").write_text("class Plugin:\n    def on_message(self, message, ctx): pass\n", encoding="utf-8")
        app.action({"action": "install", "path": str(source), "trusted": True})
    button(page, "刷新状态").click()
    page.get_by_label("搜索名称或功能").fill("movie_calendar")
    summary = page.locator(".plugin-description")
    expect(summary).to_have_attribute("title", description)
    expect(page.locator(".plugin-copy .row small")).to_have_text("本地")
    assert summary.evaluate("el => el.scrollHeight > el.clientHeight")
    picture("plugin-long-100")
    page.get_by_text("movie_calendar", exact=True).click()
    expect(page.get_by_role("dialog")).to_contain_text("本地安装 · movie_calendar")
    expect(page.get_by_role("dialog").get_by_text(description, exact=True)).to_be_visible()
    picture("plugin-text-100")
    page.keyboard.press("Escape")


def migration_check(page, app, picture):
    with TemporaryDirectory(dir=app.directory.parent) as temp:
        source = Path(temp)
        account = app.store.load()["wechat_account"]
        old_library = source / "Downloads" / "星瞳点歌库"
        old_library.mkdir(parents=True)
        (old_library / "曲库.json").write_text("[]", encoding="utf-8")
        bot = {"backend": "native_text", "wechat_account": account, "media": {"songs": "示例曲库"},
               "plugins": {"custom_filter": {"enabled": True}}}
        for name, data in (("bot_config", bot), ("members_config", {"groups": {ROOM: []}}), ("llm_config", {})):
            (source / (name + ".json")).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        button(page, "系统设置").click()
        button(page, "备份与迁移").click()
        button(page, "导入旧配置").click()
        page.locator("#legacy-path").fill(str(source))
        with patch.object(Path, "home", return_value=source):
            button(page, "预览").click()
            expect(page.locator("dialog li").filter(has_text="未找到可迁移的")).to_contain_text("曲库")
            expect(page.get_by_role("dialog")).to_contain_text(account)
            expect(page.get_by_role("dialog")).to_contain_text("agy-tui/gemini-helium")
            picture("migration-preview")
            selection = page.get_by_role("checkbox", name="使用这台电脑下载目录里的原曲库")
            expect(selection).not_to_be_checked()
            selection.check()
            with page.expect_response(lambda r: r.url.endswith("/api/action") and r.request.post_data_json["action"] == "migrate"):
                button(page, "重新预览").click()
            expect(selection).not_to_be_checked()
        # 在预览和导入之间补上曲库，确认展示的是实际返回值。
        library = source / "示例曲库"
        library.mkdir()
        (library / "曲库.json").write_text("[]", encoding="utf-8")
        button(page, "应用导入").click()
        with page.expect_response(lambda r: r.url.endswith("/api/action") and r.request.post_data_json["action"] == "migrate") as response:
            button(page, "确认导入").click()
        result = response.value.json()
        dialog = page.get_by_role("dialog", name="迁移结果")
        expect(dialog.locator("li")).to_have_text(result["details"])
        expect(dialog).to_contain_text(result["rollback"])
        expect(dialog).to_contain_text("custom_filter")
        expect(dialog.locator("li").filter(has_text="复用")).to_contain_text("曲库")
        expect(dialog).not_to_contain_text(str(library))
        expect(dialog.locator("li").filter(has_text="未找到可迁移的")).not_to_contain_text("曲库")
        assert app.store.load()["media"]["songs"] == str(library) and not app.runtime.running
        picture("migration-small")
        page.set_viewport_size(PHONE)
        picture("migration-mobile")
        button(page, "完成").click()
        expect(page.locator(".account")).to_have_attribute("title", account)
        assert page.locator(".account span").evaluate("el => el.scrollWidth > el.clientWidth")
        page.set_viewport_size(SMALL)
        button(page, "模型连接").click()
        model = page.locator('[name="llm.model"]')
        model.fill("未保存的测试模型")
        with page.expect_response(lambda r: r.url.endswith("/api/live?view=status"), timeout=8000) as update:
            app.action({"action": "theme", "theme": "dark"})
        payload = update.value.json()
        assert not {"config", "avatar", "plugins", "logs", "tasks"} & payload.keys()
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        expect(model).to_have_value("未保存的测试模型")
        picture("live-draft")
        print("迁移预览与实际曲库差异、备份编号、低分辨率长账号与五秒轮询草稿保留通过")


def check(label="screens", review=None, photo=None):
    folder = Path.cwd() / ".runtime" / label
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temp, sync_playwright() as browser_api:
        receiver = Receiver()
        app = Management(temp, backend_factory=lambda: receiver)
        browser = browser_api.chromium.launch(headless=True)
        try:
            with serve(app) as service, patch("ajie.community.LocalVoice.available_voices", return_value=("星瞳", "炫神")):
                problems = []

                def new_page(size, scale):
                    page = browser.new_page(viewport=size, locale="zh-CN", color_scheme="light", device_scale_factor=scale)
                    page.on("pageerror", lambda error: problems.append(str(error)))
                    page.on("console", lambda entry: problems.append(entry.text) if entry.type == "error" else None)
                    page.on("response", lambda res: problems.append((res.status, res.url.split("#")[0])) if res.status >= 400 else None)
                    page.set_default_timeout(6000)
                    return page

                page = new_page(DESKTOP, 1.5)
                def picture(name):
                    page.evaluate("document.fonts.ready")
                    expect(page.get_by_text("正在读取群音色…", exact=True)).to_have_count(0)
                    expect(page.get_by_text("正在查找成员…", exact=True)).to_have_count(0)
                    if not page.locator("main").inner_text().strip():
                        raise AssertionError(f"{name} 未显示正文，浏览器错误 {problems}")
                    page.screenshot(path=str(folder / (name + ".png")), animations="disabled")
                    doc = page.evaluate("""() => [document.documentElement, ...document.querySelectorAll('main, dialog[open], .sheet-content')]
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
                            "groups":[{"id":ROOM,"name":"周三放映室","enabled":True},
                                      {"id":OTHER,"name":"周末一起去看展","enabled":False}]})
                seed_members(app)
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
                    button(page, "任务与诊断").click()
                    expect(page.locator(".task-row").first).to_be_visible()
                    picture("tasks-active")
                page.reload(wait_until="networkidle")
                button(page, "群与成员").click()
                room_voice_check(page, app, picture)
                for title, name in [("人格与试聊","persona"),("模型连接","models"),
                                    ("插件中心","plugins"),("群聊记忆","memory"),("媒体资源","media"),
                                    ("任务与诊断","tasks"),("系统设置","settings")]:
                    page.get_by_text(title, exact=True).first.click()
                    if name == "memory":
                        expect(page.get_by_text("负责每周三的放映排期", exact=True)).to_be_visible()
                    elif name == "media":
                        expect(page.locator(".resource").first).to_be_visible()
                    picture(name)
                    if name == "persona":
                        preset_check(page, app, picture)
                    elif name == "plugins":
                        room_options_check(page, app, picture)
                        member_scope_check(page, app, picture)
                draft_check(page, app, receiver, picture)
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
                page.set_viewport_size(SMALL)
                page.get_by_text("插件中心", exact=True).first.click()
                picture("small")
                switch = page.get_by_role("switch", name="启用联网搜索")
                expect(switch).not_to_be_checked()
                switch.click()
                expect(switch).to_be_checked()
                assert app.store.load()["plugins"]["web_search"]["enabled"]
                page.get_by_text("联网搜索", exact=True).first.click()
                expect(page.get_by_role("dialog")).to_be_visible()
                dismiss_notice(page)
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
                page.close()
                app.action({"action": "theme", "theme": "light"})
                page = new_page(SMALL, 1)
                page.goto(service.url, wait_until="networkidle")
                button(page, "群与成员").click()
                long_name = "周三放映室" * 9 + "0"
                expect(page.locator(".room-item button").first).to_have_attribute("title", long_name + " · " + ROOM)
                expect(page.locator(".room-caption").first).to_contain_text("#0010")
                expect(page.locator(".room-caption").nth(1)).to_contain_text("#0011")
                expect(page.locator(".rooms-grid section h2").first).to_have_text(long_name)
                picture("long-list-100")
                button(page, "插件中心").click()
                picture("plugins-100")
                long_plugin_check(page, app, picture)
                # 模拟独立的目标实例，不把另一个账号导入已有聊天记录的资料目录。
                with TemporaryDirectory(dir=folder) as profile, closing(Management(profile, backend_factory=Receiver)) as target:
                    target.action({"action": "save", "revision": target.store.load()["revision"],
                                   "changes": {"wechat.account": "wxid_example_migration_" + "0123456789" * 3}})
                    with serve(target) as local:
                        page.goto(local.url, wait_until="networkidle")
                        migration_check(page, target, picture)
                assert not problems, problems
                print("管理台全部导航、插件开关与详情、3 种尺寸及主题持久化通过")
        finally:
            browser.close()
            app.close()
