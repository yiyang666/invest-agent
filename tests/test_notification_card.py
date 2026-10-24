import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("notification_card", Path(__file__).parents[1] / "scripts/build_notification_card.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class NotificationCardTest(unittest.TestCase):
    def test_status_colors_and_evidence_retention(self):
        for kind, color in (("portfolio", "blue"), ("normal", "green"), ("action", "orange"), ("error", "red")):
            with self.subTest(kind=kind):
                card = module.build_card("日报", "日期待更新", "需人工判断", "金额1000；收益日期未知", kind)
                self.assertEqual(card["schema"], "2.0")
                self.assertEqual(card["header"]["template"], color)
                self.assertFalse(card["config"]["enable_forward"])
                self.assertEqual(card["body"]["elements"][1]["columns"][0]["elements"][0]["content"], "金额1000；收益日期未知")
                self.assertEqual(len(card["body"]["elements"]), 3)
