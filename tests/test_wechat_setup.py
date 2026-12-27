from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch


class WechatSetupTests(TestCase):
    def setUp(self):
        self.candidates = Mock(return_value=[])
        self.inspect = Mock()
        service = SimpleNamespace(wechat_candidates=self.candidates, inspect_account=self.inspect)
        self.enterContext(patch.dict(sys.modules, {"text_service": service}))
        self.native = str(Path(__file__).resolve().parents[1] / "native")
        self.enterContext(patch.object(sys, "path", [item for item in sys.path if item != self.native]))
        from ajie.wechat_setup import inspect_accounts
        self.detect = inspect_accounts
        self.candidates.assert_not_called()
        self.inspect.assert_not_called()

    def test_no_client_gives_login_step_without_reading_any_account(self):
        result = self.detect()
        self.assertEqual(result["accounts"], [])
        self.assertIn("打开微信", result["message"])
        self.inspect.assert_not_called()

    def test_single_account_still_needs_confirmation_and_refresh_reads_again(self):
        self.candidates.return_value = [41]
        self.inspect.side_effect = ["wxid_first", "wxid_second"]
        first = self.detect()
        self.assertEqual(set(first), {"accounts", "message"})
        self.assertEqual(first["accounts"], ["wxid_first"])
        self.assertIn("确认", first["message"])
        self.assertNotIn("wxid_first", first["message"])
        self.assertEqual(self.detect()["accounts"], ["wxid_second"])
        self.assertEqual(self.inspect.call_args_list, [call(41), call(41)])
        self.assertEqual(sys.path.count(self.native), 1)

    def test_multiple_accounts_can_be_selected_even_when_a_session_has_exited(self):
        self.candidates.return_value = [11, 12, 13, 14]
        self.inspect.side_effect = ["wxid_one", OSError("private path"), None, "wxid_two"]
        result = self.detect()
        self.assertEqual(result["accounts"], ["wxid_one", "wxid_two"])
        self.assertIn("点选", result["message"])
        self.assertNotIn("private path", result["message"])

    def test_duplicate_login_is_not_a_bindable_session(self):
        self.candidates.return_value = [1, 2, 3]
        self.inspect.side_effect = ["wxid_same", "wxid_other", "wxid_same"]
        result = self.detect()
        self.assertEqual(result["accounts"], ["wxid_other"])
        self.assertIn("只保留一个", result["message"])
        self.assertIn("确认", result["message"])

    def test_not_logged_in_or_incompatible_client_offers_both_next_steps(self):
        for pids in ([5], [5, 6]):
            with self.subTest(pids=pids):
                self.candidates.return_value = pids
                self.inspect.side_effect = [None, OSError()]
                result = self.detect()
                self.assertEqual(result["accounts"], [])
                self.assertIn("完成登录", result["message"])
                self.assertIn("检查微信版本", result["message"])
                self.assertIn("4.2.0.13", result["message"])

    def test_unreadable_session_offers_retry_without_guessing_version(self):
        self.candidates.return_value = [5]
        self.inspect.side_effect = PermissionError("private path")
        result = self.detect()
        self.assertEqual(result["accounts"], [])
        self.assertIn("重新检测", result["message"])
        self.assertNotIn("private path", result["message"])
        self.assertNotIn("版本", result["message"])

    def test_candidates_unavailable_hides_error_details(self):
        self.candidates.side_effect = PermissionError("private path")
        result = self.detect()
        self.assertEqual(result["accounts"], [])
        self.assertIn("重试", result["message"])
        self.assertNotIn("private path", result["message"])
        self.inspect.assert_not_called()

    def test_missing_desktop_component_has_repair_step(self):
        with patch.dict(sys.modules, {"text_service": None}):
            result = self.detect()
        self.assertEqual(result["accounts"], [])
        self.assertIn("修复安装", result["message"])
