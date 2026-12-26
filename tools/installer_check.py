"""比对 Windows Installer 中的实际文件、快捷方式与安装目录，不写当前用户注册表。"""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile
from xml.etree import ElementTree as ET

from .build_windows import ROOT, VERSION, product_version


FRONTEND_LICENSES = ("vue", "@lucide/vue", "@vue/runtime-core", "@vue/runtime-dom", "@vue/shared", "@vue/reactivity",
                     "@fontsource-variable/dm-sans", "@fontsource-variable/noto-sans-sc")
UPSTREAM_LICENSES = ("webview2-1.0.3856.49/LICENSE.txt", "webview2-1.0.3856.49/NOTICE.txt",
                     "onnxruntime-1.28.2/LICENSE", "onnxruntime-1.28.2/ThirdPartyNotices.txt",
                     "silk-python/SILK-SDK-LICENSE.txt", "proxy_tools/UPSTREAM-BSD-LICENSE.txt")
# 与对应发行包逐字节比对过的二进制。升级其中一项时应一并核对随包文本。
REDISTRIBUTABLES = {
    "sherpa_onnx/lib/onnxruntime.dll": "7f66f939a881baf4f46a2216496798edf4a1429878b646d12674aa62f27d8a25",
    "webview/lib/Microsoft.Web.WebView2.Core.dll": "8219a3135436c147f8eb02fb831e99596103eebc18b6d7b794ca93f4c67018a2",
    "webview/lib/Microsoft.Web.WebView2.WinForms.dll": "c48f8d729dc531288d2c53a6241effe7922ed1b947850b2442008a945c098c48",
    "webview/lib/runtimes/win-x64/native/WebView2Loader.dll": "eb5335edeaa6f2122c044e82aab2351dc8c9b4e0fe5e578c71922fb61be285e7",
    "webview/lib/runtimes/win-x86/native/WebView2Loader.dll": "04814b2c59314c6452d61b821a4a3a5c5f8e8577b55b985f6a7a4b59f8907ec5",
    "webview/lib/runtimes/win-arm64/native/WebView2Loader.dll": "0937030efc718f3da77c5e0978fb5046e381d0bb7b01acaad31a535a1b588a33",
}


def license_findings(bundle: Path):
    internal = bundle / "_internal"
    licenses = internal / "licenses"
    pairs = {f"licenses/{name}": ROOT / "packaging/licenses" / name for name in UPSTREAM_LICENSES}
    pairs.update({f"licenses/{name}/LICENSE": ROOT / "gui/node_modules" / name / "LICENSE"
                  for name in FRONTEND_LICENSES})
    for name in ("THIRD_PARTY_NOTICES.md", "native/UPSTREAM-LICENSE.txt", "native/vendor/minhook-1.3.4/LICENSE.txt",
                 "plugins/idiom_chain/data/LICENSE.chinese-xinhua.txt"):
        pairs[name] = ROOT / name
    problems = []
    for name, source in pairs.items():
        installed = internal / name
        if not installed.is_file():
            problems.append(f"缺少 {name}")
        elif not source.is_file() or not source.stat().st_size or installed.read_bytes() != source.read_bytes():
            problems.append(f"内容或来源不符 {name}")
    for name in ("python/LICENSE.txt", "pywin32/win32/License.txt", "pywin32/win32com/License.txt",
                 "pywin32/pythonwin/License.txt"):
        path = licenses / name
        if not path.is_file() or not path.stat().st_size:
            problems.append(f"缺少有效许可 licenses/{name}")
    for name, digest in REDISTRIBUTABLES.items():
        path = internal / name
        if not path.is_file():
            problems.append(f"缺少对应二进制 {name}")
        elif sha256(path.read_bytes()).hexdigest() != digest:
            problems.append(f"二进制版本有异，需重新核对许可 {name}")
    return problems


def verify(work: Path, wix: Path):
    product = work / f"Ajie-{VERSION}-windows-x64.msi"
    bundle = work / "dist/Ajie"
    if problems := license_findings(bundle):
        raise ValueError("随包许可文本核对失败\n" + "\n".join(problems))
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        xml = folder / "package.wxs"
        subprocess.run([wix, "msi", "decompile", product, "-x", folder, "-o", xml], check=True)
        package = ET.parse(xml).find("./{*}Package")
        if (package.get("Scope") != "perUser" or package.get("Version") != product_version()
                or package.find("./{*}MajorUpgrade") is None):
            raise ValueError("安装范围、版本或升级规则不符")
        targets = {(node.get("Directory"), node.get("Target")) for node in package.findall(".//{*}Shortcut")}
        if targets != {(d, "[#AjieExe]") for d in ("DesktopFolder", "ProgramMenuFolder")}:
            raise ValueError("启动快捷方式不完整")
        base = package.find("./{*}StandardDirectory[@Id='LocalAppDataFolder']/"
                            "{*}Directory[@Name='Programs']/{*}Directory[@Name='Ajie']")
        if base is None:
            raise ValueError("安装目录错误")
        found = set()

        def visit(node, path):
            for child in node.findall("./{*}Directory"):
                visit(child, path / child.get("Name"))
            for item in node.findall("./{*}Component/{*}File"):
                file = path / item.get("Name")
                actual = folder / "File" / item.get("Id")
                if file in found or file.read_bytes() != actual.read_bytes():
                    raise ValueError("安装文件重复或内容不符，" + str(file))
                found.add(file)

        visit(base, bundle)
        if found != {f for f in bundle.rglob("*") if f.is_file()} or len(found) != len(package.findall(".//{*}File")):
            raise ValueError("安装文件缺失或包含额外文件")
        print(f"已比对 MSI 内的 {len(found)} 个文件、当前用户安装路径、升级、快捷方式与随包许可。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--wix", type=Path, default=ROOT / ".runtime/buildtools/wix.exe")
    options = parser.parse_args()
    verify(options.work.resolve(), options.wix.resolve())
