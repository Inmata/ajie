"""实例和账号互斥在停机后可重新取得，不依赖微信进程。"""
import tempfile
from pathlib import Path
import unittest

from wxbot_framework.locking import InstanceLock


class InstanceTest(unittest.TestCase):
    def test_duplicates_are_rejected_until_release(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "default" / ".runtime" / "console.lock"
            with InstanceLock(path), InstanceLock(root / "other" / ".runtime" / "console.lock"):
                with self.assertRaisesRegex(RuntimeError, "该实例已打开"):
                    InstanceLock(path).acquire()
                account = root / "locks" / "user-wxid_trial.lock"
                with InstanceLock(account):
                    with self.assertRaisesRegex(RuntimeError, "另一个实例"):
                        InstanceLock(account, "这个微信账号已在另一个实例运行").acquire()
                with InstanceLock(account):
                    self.assertEqual(account.stat().st_size, 1)
            with InstanceLock(path):
                self.assertEqual(path.stat().st_size, 1)
