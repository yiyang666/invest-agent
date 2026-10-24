import base64
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from invest_agent.data.archive import archive_raw_payload, load_raw_payload
from invest_agent.data.contracts import FundMetadataRequest, RawFundMetadataPayload
from invest_agent.data.providers import AkshareThsFundMetadataProvider
from invest_agent.data.store import FundDataStore
from scripts.replay_ths_metadata_subset import replay


class ThsMetadataSubsetReplayTests(unittest.TestCase):
    def fixture(self, root):
        at = datetime(2026, 10, 22, 20, tzinfo=ZoneInfo("Asia/Shanghai"))
        html = '<ul class="g-dialog"><li><span class="key">基金代码</span><span class="value">000001</span></li><li><span class="key">基金简称</span><span class="value">示例联接C</span></li><li><span class="key">基金类型</span><span class="value">指数型</span></li></ul>'
        payload = json.dumps({"schema_version": 1, "responses": [
            {"fund_code": "000001", "status_code": 200, "body_base64": base64.b64encode(html.encode()).decode()},
            {"fund_code": "000002", "status_code": 403, "body_base64": ""}]}).encode()
        receipt = archive_raw_payload(root=root / 'data/raw/fund_batches', provider_id='akshare_ths_metadata',
            batch_id='parent', payload=payload, content_type='application/json', observed_at=at,
            request_parameters={'fund_codes': '000001,000002'})
        raw = RawFundMetadataPayload('akshare_ths_metadata','parent',at,payload,'application/json',
                                     'synthetic test','fund.10jqka.com.cn',{'fund_codes':'000001,000002'})
        batch = AkshareThsFundMetadataProvider(verify_akshare_install=False).normalize(
            raw, FundMetadataRequest(('000001','000002'),at), raw_content_sha256=receipt.content_sha256)
        store = FundDataStore(root / 'data/private/invest_agent.sqlite3'); store.initialize()
        self.assertEqual(store.publish_fund_metadata_batch(batch).quality_report.status.value, 'fail')
        return at, receipt.content_sha256

    def test_successful_response_can_be_replayed_without_changing_failed_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); at, original_hash = self.fixture(root)
            first = replay(root,'parent',['000001'],at)
            self.assertEqual(first['quality_status'], 'pass')
            self.assertEqual(first['published_records'], 1)
            second = replay(root,'parent',['000001'],at)
            self.assertEqual(first['child_batch_id'], second['child_batch_id'])
            parent = load_raw_payload(root=root/'data/raw/fund_batches',provider_id='akshare_ths_metadata',batch_id='parent')
            self.assertEqual(parent.content_sha256, original_hash)
            with FundDataStore(root/'data/private/invest_agent.sqlite3').session() as con:
                self.assertEqual(con.execute("SELECT quality_status FROM data_batches WHERE batch_id='parent'").fetchone()[0], 'fail')
                self.assertEqual(con.execute("SELECT COUNT(*) FROM fund_metadata_observations WHERE fund_code='000002'").fetchone()[0], 0)

    def test_failed_response_is_not_eligible_for_subset_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); at,_=self.fixture(root)
            with self.assertRaises(ValueError):
                replay(root,'parent',['000002'],at)


if __name__ == '__main__':
    unittest.main()
