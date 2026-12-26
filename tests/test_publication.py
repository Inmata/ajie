"""发布源码只含程序资源，配置由新实例初始化。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools.check_publication import inspect


class PublicationTests(TestCase):
    def test_profiles_are_excluded_by_name_even_without_a_recognizable_token(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plugin.json").write_text("{}", encoding="utf8")
            self.assertTrue(inspect(root)["passed"])
            profile = root / "personal"
            profile.mkdir()
            for name in ("Ajie.JSON", "avatar.png", "llm_config.json", "曲库.json"):
                (profile / name).write_bytes(b"{}")
            result = inspect(root)
            self.assertFalse(result["passed"])
            self.assertEqual({item["file"] for item in result["findings"]},
                             {"personal/" + p.name for p in profile.iterdir()})

    def test_native_marker_is_reported_by_file_without_its_value(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = "虚构的私人标记"
            (root / "synthetic.bin").write_bytes(b"!" + marker.encode("utf-16le"))
            result = inspect(root, [marker])
            self.assertEqual(result["findings"], [{"file": "synthetic.bin", "kind": "known_private_marker"}])
            self.assertNotIn(marker, json.dumps(result, ensure_ascii=False))
