"""Windows 桌面窗口和通知区共用同一个本机管理服务。"""
from __future__ import annotations

from PIL import Image
from .runtime import ROOT


class Desktop:
    def __init__(self, manager, url):
        import pystray
        import webview

        self.manager = manager
        self.exiting = False
        self.icon = ROOT / "gui" / "dist" / "ajie.ico"
        profile = manager.directory.name
        label = "A 姐 · 管理台"
        if profile != "default":
            label += f" · {profile}"
        self.window = webview.create_window(label, url, width=1216, height=820, min_size=(800, 580),
                                            background_color="#F4F7F7", text_select=True, zoomable=True)
        self.window.events.closing += self.on_closing
        self.window.events.before_show += self.check_renderer
        self.window.events.shown += self.on_shown
        avatar = manager.directory / "avatar.png"
        with Image.open(avatar if avatar.exists() else self.icon) as source:
            tile = source.convert("RGBA")
        menu = pystray.Menu(pystray.MenuItem("打开管理台", self.show, default=True),
                             pystray.Menu.SEPARATOR, pystray.MenuItem("停止机器人并退出", self.quit))
        self.tray = pystray.Icon("Ajie", tile, label, menu)
        self.unsupported = False

    def check_renderer(self):
        if self.window.gui.renderer != "edgechromium":
            self.unsupported = True

    def on_shown(self):
        if self.unsupported:
            self.quit()

    def on_closing(self):
        if not self.exiting and self.manager.runtime.running and self.tray.visible:
            self.window.hide()
            return False

    def show(self):
        self.window.show()
        self.window.restore()

    def quit(self):
        self.exiting = True
        self.window.destroy()

    def run(self):
        import webview
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.settings["ALLOW_FILE_URLS"] = False
        self.tray.run_detached()
        try:
            webview.start(gui="edgechromium", icon=str(self.icon), private_mode=True,
                          storage_path=str(self.manager.directory / ".runtime" / "webview"))
        finally:
            self.tray.stop()
        if self.unsupported:
            raise RuntimeError("请安装 Microsoft Edge WebView2 运行时后再打开管理台")
