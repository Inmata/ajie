"""原生收发后端；框架和插件只依赖公开接口。"""
from __future__ import annotations

import logging
import sys
import uuid
from dataclasses import replace
from pathlib import Path

from .. import diagnostics as diag
from ..messaging.message import Message
from .voice_asr import VoiceTranscriber

logger = logging.getLogger("NativeText")
CAPABILITIES = frozenset({"text.receive", "text.send"})
TEXT_CAPABILITIES_BASE = CAPABILITIES | frozenset({"friend.text.receive", "friend.text.send",
                                                   "group.text.receive", "group.text.send",
                                                   "group.text.mention"})
IMAGE_CAPABILITIES = frozenset({"image.receive", "friend.image.receive", "group.image.receive"})
# 图片事件依赖 V4 媒体队列，下载依赖原生 CDN 接口；两者都编译进当前 DLL 才声明能力。
IMAGE_RECEIVE_EXPORT = b"WxPollMediaMessageV4"
IMAGE_DOWNLOAD_EXPORT = b"WxDownloadImage"
GROUP_IMAGE_SEND = "group.image.send"
VOICE_SEND = "voice.send"
TEXT_DLL = Path(__file__).resolve().parents[2] / "native/build_text/text_bridge.dll"


def compiled_bridge_exports(path=None):
    """只读查看已编译桥接的导出；文件缺失或无法解析时按没有图片能力处理。"""
    try:
        import pefile
        with pefile.PE(str(path or TEXT_DLL)) as pe:
            return frozenset(item.name for item in pe.DIRECTORY_ENTRY_EXPORT.symbols)
    except Exception:
        return frozenset()


def text_capabilities(exports=None):
    """按实际选中的接收协议声明能力。

    旧 V3/V2 桥接没有图片队列和下载接口，不能只凭配置声明图片能力，
    否则依赖图片的插件会通过检查却始终收不到图。
    """
    exports = compiled_bridge_exports() if exports is None else frozenset(exports)
    capabilities = TEXT_CAPABILITIES_BASE
    if {IMAGE_RECEIVE_EXPORT, IMAGE_DOWNLOAD_EXPORT} <= exports:
        capabilities |= IMAGE_CAPABILITIES
    if b"WxSendImage" in exports:
        capabilities |= {GROUP_IMAGE_SEND}
    if b"WxSendVoice" in exports:
        capabilities |= {VOICE_SEND}
    return capabilities


def text_scope(capabilities=None):
    """按实际声明的能力描述收发范围；没有图片能力时不能写“群图片”。"""
    capabilities = TEXT_CAPABILITIES if capabilities is None else frozenset(capabilities)
    scope = "文件传输助手、好友和群聊文本"
    if IMAGE_CAPABILITIES <= capabilities:
        scope += "及群图片"
    if VOICE_SEND in capabilities:
        scope += "、语音条发送"
    return scope


# 启动时按当前 DLL 的实际导出计算；重编桥接后需重启机器人重新探测。
TEXT_CAPABILITIES = text_capabilities()


class NativeFileHelperBackend:
    scope = "文件传输助手文本"
    def __init__(self, root, config):
        native = Path(root) / "native"
        if not native.is_dir():
            raise RuntimeError("未找到已验证的原生适配目录")
        # 后端模块按需导入；查看插件和检查配置不需要打开微信。
        if str(native) not in sys.path:
            sys.path.insert(0, str(native))
        from filehelper_service import NativeFileHelperService
        self.raw = NativeFileHelperService(pid=config.get("wechat_pid"), preserve_reports=False)
        self.session_id = uuid.uuid4().hex

    def start(self, emit):
        def relay(_client, protocol, data, _service):
            message = Message.from_native(protocol, data, self.session_id)
            root = diag.current_root() if diag.active() else None
            if root:
                message = replace(message, trace_ref=root, trace_scope=diag.current_scope())
            emit(message)
        self.raw.register_msg_handler(relay)
        return self.raw.start()

    @property
    def last_error(self):
        return self.raw.last_error

    @property
    def pid(self):
        return self.raw.pid

    def send_text(self, chat_id, text):
        return self.raw.send_text(chat_id, text)

    def stop(self):
        return self.raw.stop()


def image_rooms(config):
    rooms = config.get("chat_allowlist")
    images = config.get("image_allowlist", rooms)
    if rooms is None:
        return images
    return frozenset(rooms).intersection(images)


class NativeTextBackend(NativeFileHelperBackend):
    def stop(self):
        result = self.raw.stop()
        if self._owns_transcriber and self.raw.transcriber is not None:
            self.raw.transcriber.close()
        return result

    @property
    def scope(self):
        # 连接日志会展示该范围；必须与后端实际声明的图片能力一致。
        return text_scope()

    def __init__(self, root, config, *, voice_rooms=(), trace_rooms=(), transcriber=None):
        native = Path(root) / "native"
        if not native.is_dir():
            raise RuntimeError("未找到原生适配目录")
        if str(native) not in sys.path:
            sys.path.insert(0, str(native))
        from text_service import NativeTextService
        model = Path(config.get("media", {}).get("asr") or Path(root) / ".runtime/voice-asr")
        self._owns_transcriber = transcriber is None and "ajie_version" not in config
        if self._owns_transcriber and voice_rooms and (model / "model.int8.onnx").is_file() and (model / "tokens.txt").is_file():
            try:
                transcriber = VoiceTranscriber(model)
            except (ImportError, OSError, RuntimeError) as error:
                logger.warning("本机语音模型未启动：%s", type(error).__name__)
            else:
                logger.info("本机群语音转写已启用")
        self.raw = NativeTextService(pid=config.get("wechat_pid"), account=config.get("wechat_account"),
                                     media_directory=config.get("image_directory"), report_directory=config.get("report_directory"),
                                     image_allowlist=image_rooms(config),
                                     voice_rooms=voice_rooms, transcriber=transcriber, trace_rooms=trace_rooms,
                                     preserve_reports=False)
        self.session_id = uuid.uuid4().hex

    def diagnostics(self):
        router = self.raw.router
        return {"account_ready": bool(self.raw.self_wxid),
                "account_source": "current_process",
                "self_wxid": self.raw.self_wxid,
                "bound_account": self.raw.preferred_account,
                "unidentified_messages": router.unidentified,
                "unparsed_groups": router.unparsed_groups,
                "ignored_self_messages": router.ignored_self,
                "mention_messages": self.raw.mention_messages,
                "image_messages": self.raw.image_messages}

    def chats(self):
        return list(self.raw.chats.values())

    def send_at_text(self, room_wxid, content, at_list):
        return self.raw.send_at_text(room_wxid, content, at_list)

    def send_image(self, room_wxid, path):
        return self.raw.send_image(room_wxid, path)

    def send_voice(self, chat_id, path):
        return self.raw.send_voice(chat_id, path)

    def read_room_directory(self, room_wxid):
        return self.raw.read_room_directory(room_wxid)
