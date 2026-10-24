from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

from scripts.build_satellite_observation_pool import validate_route, validate_unique_families
from scripts.collect_satellite_route_rules import normalize_init
from scripts.sync_fund_fee_rules import _parse_redemption_tier


class SatellitePoolBuildTests(unittest.TestCase):
    def test_global_capacity_threshold_requires_finite_observed_daily_capacity(self):
        for remaining in (None, "100", "99999999999999.99"):
            args = list(self.fixture())
            args[1]["minimum_daily_capacity_cny"] = "1000"
            args[2]["observed_remaining_daily_capacity_cny"] = remaining
            with self.subTest(remaining=remaining), self.assertRaises(ValueError):
                validate_route(*args)
        args = list(self.fixture())
        args[1]["minimum_daily_capacity_cny"] = "1000"
        args[2]["observed_remaining_daily_capacity_cny"] = "1000"
        self.assertEqual(validate_route(*args)["minimum_daily_capacity_cny"], "1000")

    def test_active_qdii_is_never_tagged_as_etf_linked(self):
        args = list(self.fixture())
        args[1].update(vehicle_kind="主动股票QDII", tags=["QDII", "ETF联接"])
        with self.assertRaises(ValueError):
            validate_route(*args)
        args[1]["tags"] = ["QDII", "非LOF", "主动股票"]
        self.assertNotIn("ETF联接", validate_route(*args)["tags"])

    def test_two_share_classes_cannot_be_admitted_as_two_observations(self):
        a = {"fund_family_id": "family1", "fund_name": "示例医疗联接A", "management_company": "示例公司"}
        c = {"fund_family_id": "family1", "fund_name": "示例医疗联接C", "management_company": "示例公司"}
        with self.assertRaises(ValueError):
            validate_unique_families([a, c])
        c["fund_family_id"] = "incorrectly_separate_family"
        with self.assertRaises(ValueError):
            validate_unique_families([a, c])

    def fixture(self):
        now = datetime(2026, 10, 22, 20, tzinfo=ZoneInfo("Asia/Shanghai"))
        meta = {"fund_name": "示例医疗联接C", "raw_fields_json": json.dumps({
            "基金全称": "示例医疗联接C", "业绩比较基准": "中证医疗指数收益率*95%"}),
            "batch_id": "passed-metadata"}
        identities = SimpleNamespace(metadata={"012323": meta}, check=lambda c, n: {"status": "verified"})
        group = {"id": "cn_medical", "name": "国内医疗", "region": "中国A股",
                 "risk_cluster": "healthcare", "representativeness": "中证医疗"}
        planned = {"fund_code": "012323", "share_class": "C", "role": "representative", "benchmark_term": "中证医疗"}
        evidence = {"fund_code": "012323", "fund_name": "示例医疗联接C", "observed_at": "2026-10-22T19:00:00+08:00",
                    "purchase_status": "open", "minimum_purchase_cny": "100", "maximum_single_purchase_cny": "10000",
                    "fee_rule": {"fund_code": "012323", "discounted_first_tier_purchase_fee_rate": 0,
                                 "sales_service_fee_rate_display": "0.20%",
                                 "redemption_fee_tiers": [
                                     _parse_redemption_tier({"time": "7天以下", "rate": "1.5%"}),
                                     _parse_redemption_tier({"time": "7天以上(包含)", "rate": "0%"})],
                                 "zero_redemption_fee_min_holding_days": 7}}
        return group, planned, evidence, identities, now

    def test_valid_channel_observation_never_implies_strategy_admission(self):
        result = validate_route(*self.fixture())
        self.assertTrue(result["channel_eligible_at_verification"])
        self.assertFalse(result["advisory_signal_allowed"])
        self.assertEqual(result["strategy_admission"], "not_approved")
        self.assertFalse(result["daily_capacity_threshold_verified"])
        self.assertEqual(result["observation_tier"], "regional_capacity_pending")

    def test_legacy_silent_zero_snapshot_is_rejected_on_replay(self):
        for key, value in (("rate_display", "--"), ("label", "unknown"), ("rate", 0)):
            args = list(self.fixture())
            args[2]["fee_rule"]["redemption_fee_tiers"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_route(*args)

    def test_wrong_exposure_share_identity_or_channel_state_fails_closed(self):
        changes = [
            ("planned", "benchmark_term", "国证港股通创新药"),
            ("planned", "share_class", "A"),
            ("evidence", "fund_code", "012321"),
            ("evidence", "fund_name", "示例云计算增强C"),
            ("evidence", "purchase_status", "unknown"),
            ("evidence", "purchase_status", "unavailable"),
            ("evidence", "observed_at", "2026-10-21T19:00:00+08:00"),
            ("evidence", "observed_at", "2026-10-22T21:00:00+08:00"),
            ("evidence", "maximum_single_purchase_cny", "10"),
            ("evidence", "observed_remaining_daily_capacity_cny", "0"),
            ("evidence", "fee_rule", {}),
        ]
        for target, key, value in changes:
            with self.subTest(target=target, key=key, value=value):
                group, planned, evidence, identities, now = self.fixture()
                (planned if target == "planned" else evidence)[key] = value
                with self.assertRaises(ValueError):
                    validate_route(group, planned, evidence, identities, now)

    def test_quarantine_wins_even_when_code_name_and_benchmark_match(self):
        args = list(self.fixture())
        args[3].check = lambda c, n: {"status": "quarantined"}
        with self.assertRaises(ValueError):
            validate_route(*args)

    def response(self):
        return {"ok": True, "data": {"data": {"buyStatus": "1", "minBuy": "1", "maxBuy": "1000",
                "paramOpenFundAccBean": {"fundCode": "021030", "fundName": "示例创新药A", "productType": "0101"},
                "bankAccount": "SENSITIVE_TEST_VALUE", "custId": "SENSITIVE_CUSTOMER"}}}

    def test_channel_normalizer_excludes_account_data_and_does_not_invent_daily_limits(self):
        row = normalize_init("021030", self.response())
        self.assertIn(row["purchase_status"], {"open", "limited"})
        self.assertIsNone(row["product_daily_limit_cny"])
        self.assertIsNone(row["observed_remaining_daily_capacity_cny"])
        self.assertNotIn("SENSITIVE", json.dumps(row))

    def test_unavailable_missing_status_or_wrong_code_cannot_become_open(self):
        for change in ("wrong_code", "missing_status", "no_capacity", "pension", "new_subscription"):
            response = self.response(); data = response["data"]["data"]
            if change == "wrong_code": data["paramOpenFundAccBean"]["fundCode"] = "012321"
            if change == "missing_status": data.pop("buyStatus")
            if change == "no_capacity": data["remainderBuyAmountOfDay"] = "0"
            if change == "pension": data["paramOpenFundAccBean"]["productType"] = "0105"
            if change == "new_subscription": data["paramOpenFundAccBean"]["buyUrl"] = "ren"
            with self.subTest(change=change):
                self.assertNotIn(normalize_init("021030", response)["purchase_status"], {"open", "limited"})


if __name__ == "__main__":
    unittest.main()
