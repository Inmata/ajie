"""比对 Windows Installer 中的实际文件、快捷方式与安装目录，不写当前用户注册表。"""
import argparse
from pathlib import Path
import subprocess
import tempfile
from xml.etree import ElementTree as ET

from .build_windows import ROOT, VERSION, product_version


def verify(work: Path, wix: Path):
    product = work / f"Ajie-{VERSION}-windows-x64.msi"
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
        bundle = work / "dist/Ajie"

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
        print(f"已比对 MSI 内的 {len(found)} 个文件、当前用户安装路径、升级与快捷方式。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--wix", type=Path, default=ROOT / ".runtime/buildtools/wix.exe")
    options = parser.parse_args()
    verify(options.work.resolve(), options.wix.resolve())
