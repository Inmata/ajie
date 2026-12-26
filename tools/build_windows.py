"""构建仅当前账户使用的 Windows 安装包。构建产物与实例数据分开。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
from xml.etree import ElementTree as ET

from ajie import VERSION

ROOT = Path(__file__).resolve().parents[1]
UPGRADE = uuid.UUID("06667e5e-2302-4815-b3c1-63d54b8b0785")


def product_version():
    # Windows Installer 比较前三段数字。候选包低于正式 1.0.0，支持后续就地升级。
    match = re.fullmatch(r"1\.0\.0-rc\.(\d+)", VERSION)
    return f"0.99.{match[1]}" if match else VERSION


def manifest(bundle: Path, source: Path):
    wix = ET.Element("Wix", xmlns="http://wixtoolset.org/schemas/v4/wxs")
    package = ET.SubElement(wix, "Package", Name=f"A 姐 {VERSION}", Manufacturer="Inmata",
                            Language="2052", Codepage="936", Version=product_version(),
                            Scope="perUser", UpgradeCode=str(UPGRADE), Compressed="yes")
    ET.SubElement(package, "MajorUpgrade", DowngradeErrorMessage="已安装更新版本的 A 姐。")
    ET.SubElement(package, "MediaTemplate", EmbedCab="yes")
    ET.SubElement(package, "Icon", Id="AjieIcon", SourceFile=str(ROOT / "gui/public/ajie.ico"))
    ET.SubElement(package, "Property", Id="ARPPRODUCTICON", Value="AjieIcon")
    local = ET.SubElement(package, "StandardDirectory", Id="LocalAppDataFolder")
    programs = ET.SubElement(local, "Directory", Id="UserPrograms", Name="Programs")
    install = ET.SubElement(programs, "Directory", Id="INSTALLFOLDER", Name="Ajie")
    for directory in ("DesktopFolder", "ProgramMenuFolder"):
        ET.SubElement(package, "StandardDirectory", Id=directory)
    feature = ET.SubElement(package, "Feature", Id="Desktop", Title="A 姐", Level="1")
    components = {Path("."): install}
    folders = defaultdict(list)
    for file in sorted(bundle.rglob("*")):
        if file.is_file():
            relative = file.relative_to(bundle)
            if any(part in {".runtime", "profiles", "logs", ".git", "__pycache__"} for part in relative.parts):
                raise ValueError("构建产物混入了本机数据，请使用新的构建目录")
            folders[relative.parent].append(file)

    for path in sorted(folders, key=lambda p: len(p.parts)):
        parent = Path(".")
        for segment in path.parts:
            current = parent / segment
            if current not in components:
                components[current] = ET.SubElement(components[parent], "Directory", Name=segment,
                                                    Id=f"Folder{len(components)}")
            parent = current
        guid = uuid.uuid5(UPGRADE, path.as_posix().casefold())
        tag = guid.hex
        node = ET.SubElement(components[path], "Component", Id="Group" + tag, Guid=str(guid))
        # 同目录文件随应用整体升级，安装状态登记在当前用户下，实例目录不进入 MSI。
        ET.SubElement(node, "RegistryValue", Root="HKCU", Key=r"Software\Inmata\Ajie\Components",
                      Name=tag, Type="integer", Value="1", KeyPath="yes")
        ET.SubElement(node, "RemoveFolder", Id="Uninstall" + tag, On="uninstall")
        for file in folders[path]:
            attrs = {"Id": "AjieExe"} if file == bundle / "Ajie.exe" else {}
            ET.SubElement(node, "File", Source=str(file), **attrs)
        if path == Path("."):
            for directory in ("DesktopFolder", "ProgramMenuFolder"):
                ET.SubElement(node, "Shortcut", Id=directory + "Ajie", Directory=directory,
                              Name="A 姐", Target="[#AjieExe]", WorkingDirectory="INSTALLFOLDER", Icon="AjieIcon")
        ET.SubElement(feature, "ComponentRef", Id="Group" + tag)
    ET.indent(wix)
    ET.ElementTree(wix).write(source, encoding="utf-8", xml_declaration=True)


def installer(work, wix):
    source = work / "Ajie.wxs"
    manifest(work / "dist/Ajie", source)
    product = work / f"Ajie-{VERSION}-windows-x64.msi"
    subprocess.run([str(wix), "build", "-arch", "x64", "-dcl", "medium", str(source), "-o", str(product)],
                   cwd=ROOT, check=True)
    return product


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="不存在的新构建目录")
    parser.add_argument("--wix", type=Path, default=ROOT / ".runtime/buildtools/wix.exe")
    args = parser.parse_args()
    work = args.out.resolve()
    work.mkdir(parents=True, exist_ok=False)
    subprocess.run([shutil.which("npm.cmd"), "--prefix", "gui", "run", "build"], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "-B", "-m", "PyInstaller", "--distpath", str(work / "dist"),
                    "--workpath", str(work / "work"), "packaging/Ajie.spec"], cwd=ROOT, check=True)
    print(installer(work, args.wix.resolve()))


if __name__ == "__main__":
    main()
