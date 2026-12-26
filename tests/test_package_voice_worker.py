from pathlib import Path
import shutil
import tempfile
import unittest

from tools.package_check import check_voice_worker


class PackageVoiceWorkerTests(unittest.TestCase):
    def test_external_worker_requires_its_packaged_trace_module(self):
        source = Path(__file__).resolve().parents[1] / "wxbot_framework/integrations"
        with tempfile.TemporaryDirectory() as scratch:
            bundle = Path(scratch) / "安装目录"
            scripts = bundle / "_internal/wxbot_framework/integrations"
            scripts.mkdir(parents=True)
            shutil.copyfile(source / "voice_local.py", scripts / "voice_local.py")
            with self.assertRaisesRegex(RuntimeError, "No module named 'voice_trace'"):
                check_voice_worker(bundle)
            shutil.copyfile(source / "voice_trace.py", scripts / "voice_trace.py")
            check_voice_worker(bundle)
