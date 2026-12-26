# -*- mode: python ; coding: utf-8 -*-
"""仅从源码清单、前端产物和随附许可证组装 Windows 桌面包。"""
from importlib.metadata import distribution
from pathlib import Path
import subprocess
import sys

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

root = Path(SPECPATH).parent
assets = [(str(root / "gui/dist"), "gui/dist"), (str(Path(sys.base_prefix) / "LICENSE.txt"), "licenses/python")]
tracked = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z", "--", "plugins"]).decode().split("\0")
for name in tracked:
    if name and not name.startswith("plugins/_template/") and Path(name).suffix in {".py", ".txt", ".json", ".png"}:
        assets.append((str(root / name), str(Path(name).parent)))
for name in ("native/UPSTREAM-LICENSE.txt", "native/compatibility.json", "native/filehelper_service.py",
             "native/text_service.py", "native/run_selftest.py", "native/build_text/text_bridge.dll",
             "native/vendor/minhook-1.3.4/LICENSE.txt", "native/vendor/minhook-1.3.4/AUTHORS.txt",
             "wxbot_framework/integrations/voice_local.py", "wxbot_framework/integrations/voice_trace.py",
             "THIRD_PARTY_NOTICES.md"):
    assets.append((str(root / name), str(Path(name).parent)))

for name in ("bottle", "cffi", "clr_loader", "miniaudio", "numpy", "pefile", "pillow", "pycparser",
             "proxy_tools", "pyinstaller", "pystray", "pythonnet", "pywebview", "pywin32", "sherpa-onnx", "silk-python", "six",
             "typing_extensions", "tzdata"):
    dist = distribution(name)
    for item in dist.files:
        if item.name.lower().startswith(("license", "licence", "copying", "notice")):
            assets.append((str(dist.locate_file(item)), str(Path("licenses", name, item.parent))))
for module in ("vue", "@lucide/vue", "@vue/runtime-core", "@vue/runtime-dom", "@vue/shared", "@vue/reactivity",
               "@fontsource-variable/dm-sans", "@fontsource-variable/noto-sans-sc"):
    assets.append((str(root / "gui/node_modules" / module / "LICENSE"), "licenses/" + module))
for name in ("webview2-1.0.3856.49/LICENSE.txt", "webview2-1.0.3856.49/NOTICE.txt",
             "onnxruntime-1.28.2/LICENSE", "onnxruntime-1.28.2/ThirdPartyNotices.txt",
             "silk-python/SILK-SDK-LICENSE.txt", "proxy_tools/UPSTREAM-BSD-LICENSE.txt"):
    assets.append((str(root / "packaging/licenses" / name), str(Path("licenses", name).parent)))

options = dict(pathex=[str(root)], excludes=["pytest", "playwright", "tkinter", "PyQt5", "PySide6"],
               noarchive=False, optimize=0)
core = Analysis([str(root / "main.py")], binaries=collect_dynamic_libs("sherpa_onnx"), datas=assets,
                hiddenimports=collect_submodules("wxbot_framework") + [
                    "webview.platforms.winforms", "webview.platforms.edgechromium", "pystray._win32",
                    "pefile", "pysilk", "sherpa_onnx", "plugins._shared.stickers", "plugins._shared.features",
                    "plugins._shared.idiom_state", "plugins._shared.participation"],
                **options)
audio = Analysis([str(root / "wxbot_framework/integrations/voice_encode.py")], **options)
desktop = EXE(PYZ(core.pure), core.scripts, [], exclude_binaries=True, name="Ajie",
              icon=str(root / "gui/public/ajie.ico"), console=False, upx=False)
encoder = EXE(PYZ(audio.pure), audio.scripts, [], exclude_binaries=True, name="AjieAudio",
              console=True, upx=False)
bundle = COLLECT(desktop, encoder, core.binaries, core.datas, audio.binaries, audio.datas,
                 name="Ajie", upx=False)
