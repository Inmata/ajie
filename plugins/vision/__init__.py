"""按群识图。缓存跟随当前插件实例，换包和停用同时结束复用。"""
from collections import OrderedDict
from threading import Lock

from plugins._shared.features import WithHistory
from wxbot_framework import diagnostics as diag


class Vision:
    def __init__(self, client):
        self.client = client
        self.recent = OrderedDict()
        self.lock = Lock()

    def analyze_image(self, path, prompt, *, max_chars, timeout, room=None, md5=None):
        key = None
        if room is not None:
            # 微信有原图编号时，后续问答共用整体描述。无编号时限定同一文件内容和问题。
            if md5:
                key = (room, md5.lower())
            elif path and hasattr(self.client, "image_content_digest"):
                key = (room, self.client.image_content_digest(path), prompt)
        if key:
            with self.lock:
                cached = self.recent.get(key)
                if cached is not None:
                    self.recent.move_to_end(key)
            if cached is not None:
                diag.emit("vision.attempt", status="cached")
                return cached
        result = self.client.analyze_image(path, prompt, max_chars=min(max_chars, self.client.max_result_chars),
                                           timeout=timeout)
        if key and result.text.strip():
            with self.lock:
                self.recent[key] = result
                self.recent.move_to_end(key)
                if len(self.recent) > 64:
                    self.recent.popitem(last=False)
        return result


class Plugin(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        ctx.provide("tools.vision", Vision(ctx.magpie))
