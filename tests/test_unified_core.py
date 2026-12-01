"""Offline unit tests for unified_core."""

import unittest

from unified_core import (
    EPLUS_STAGES,
    filter_catalog_rows,
    format_offer_summary,
    format_period_ru,
    is_paid_eplus_step,
    normalize_card_fields,
    parse_adb_devices,
    parse_eplus_output,
)


class UnifiedCoreTests(unittest.TestCase):
    def test_parse_adb_devices(self) -> None:
        raw = "List of devices attached\n127.0.0.1:26624\tdevice\nemulator-5554\toffline\n"
        self.assertEqual(
            parse_adb_devices(raw),
            [("127.0.0.1:26624", "device"), ("emulator-5554", "offline")],
        )

    def test_paid_step_guard(self) -> None:
        self.assertFalse(is_paid_eplus_step(0))
        self.assertFalse(is_paid_eplus_step(1))
        for step in (2, 3, 4, 5):
            self.assertTrue(is_paid_eplus_step(step))
        self.assertEqual(len(EPLUS_STAGES), 6)

    def test_filter_catalog_rows(self) -> None:
        rows = [
            {"plan": "AI Ultra 20 ТБ", "kind": "базовый", "product": "g1.play.20tb", "offer": ""},
            {"plan": "AI Pro 5 ТБ", "kind": "пробный", "product": "g1.5tb.ai", "offer": "eft-12month"},
            {"plan": "AI Plus 2 ТБ", "kind": "акция", "product": "g1.2tb", "offer": "promo-1m"},
        ]
        self.assertEqual(len(filter_catalog_rows(rows, kind_filter="пробный")), 1)
        self.assertEqual(len(filter_catalog_rows(rows, ultra_only=True)), 1)
        self.assertEqual(len(filter_catalog_rows(rows, search="eft-12month")), 1)

    def test_format_period_and_summary(self) -> None:
        self.assertEqual(format_period_ru("P1Y"), "1 г.")
        self.assertEqual(format_period_ru("P6M"), "6 мес.")
        row = {
            "phases": [
                {"price": "Free", "period": "P1Y", "cycles": 1},
                {"price": "€21.99", "period": "P1M", "cycles": 0},
            ]
        }
        self.assertEqual(format_offer_summary(row), ("Free", "1 г.", "€21.99/мес."))

    def test_parse_eplus_output(self) -> None:
        sample = (
            "Android 12 (SDK 32), ABI arm64-v8a\n"
            "  Processing account: current@device\n"
            "   offer 12months-eft → 0 (P1Y)\n"
            "   offer null → 21990000 (P1M)\n"
            "   Selected Google Play offer ID: 12months-eft\n"
        )
        parsed = parse_eplus_output(sample)
        self.assertEqual(parsed["device"], "Android 12 (SDK 32), ABI arm64-v8a")
        self.assertEqual(parsed["account"], "current@device")
        self.assertEqual(parsed["selected_offer"], "12months-eft")
        self.assertEqual(len(parsed["offers"]), 2)
        self.assertEqual(parsed["offers"][0]["status"], "Пробный (0)")
        self.assertEqual(parsed["offers"][1]["status"], "Платный / базовый")
        self.assertIn("Что делать дальше:", parsed["next_step"])

    def test_normalize_card_fields(self) -> None:
        self.assertEqual(
            normalize_card_fields("4111 1111 1111 1111", "12/28", "123"),
            ("4111111111111111", "1228", "123"),
        )
        with self.assertRaises(ValueError):
            normalize_card_fields("1234", "1228", "123")


if __name__ == "__main__":
    unittest.main()
