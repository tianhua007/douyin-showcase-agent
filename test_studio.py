import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import agent
import server


class StudioTests(unittest.TestCase):
    def test_inventory(self):
        with TemporaryDirectory() as d, patch.object(server, "DATA", Path(d)):
            a = server.save({"id": "a", "name": "杯子", "code": "YP-001", "qty": 2})
            with self.assertRaises(ValueError):
                server.save({"id": "b", "name": "重复", "code": "yp-001"})
            b = server.save(dict(a, orders=2))
            with self.assertRaises(ValueError):
                server.save(a)
            server.save(b, delete=True)
            with server.db() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 0)

    def test_rank_and_filter(self):
        results = [{"url": "https://a.example", "summary": "杯子款式"},
                   {"url": "javascript:void(0)", "summary": "点赞 9万"},
                   {"url": "https://b.example", "content": "随行杯 获赞 1.3万"},
                   {"url": "https://b.example", "content": "随行杯"}]
        with patch.object(agent, "call", return_value={"results": results}):
            refs = agent.search("杯子", "test")
        self.assertEqual([r["score"] for r in refs], [13000, -1])
        self.assertEqual(refs[1]["kind"], "搜索摘要")
        self.assertEqual(refs[1]["hint"], "")

    def test_writing_and_data_minimization(self):
        shot = {"visual": "近景", "line": "看看杯套", "sub": "杯套"}
        item = {"angle": "场景", "title": "标题", "caption": "发布", "shots": [shot]*4}
        response = {"choices": [{"message": {"content": json.dumps(item)}}]}
        sample = {"name": "咖啡杯", "source": "private-shop", "photos": ["private-photo"],
                  "orders": "private-order", "facts": "杯套"}
        with patch.object(agent, "call", return_value=response) as call:
            self.assertEqual(agent.draft(sample, [], "test"), item)
            self.assertNotIn("private-", str(call.call_args))
            response["choices"][0]["message"]["content"] = "{}"
            with self.assertRaises(ValueError):
                agent.draft(sample, [], "test")


if __name__ == "__main__":
    unittest.main()
