"""在隔离桌面从管理台 SVG 生成同源的 Windows 图标。"""
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright


def check():
    root = Path(__file__).resolve().parents[1] / "gui" / "public"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 512, "height": 512})
            source = (root / "ajie.svg").read_text("utf-8")
            page.set_content("<style>body{margin:0}svg{width:512px;height:512px}</style>" + source)
            raw = page.screenshot(omit_background=True)
        finally:
            browser.close()
    with Image.open(BytesIO(raw)) as picture:
        picture.save(root / "ajie.ico", format="ICO", sizes=[(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
