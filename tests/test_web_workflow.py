import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "web" / "index.html").read_text(encoding="utf-8")


class WebWorkflowTests(unittest.TestCase):
    def test_marked_blank_duplicate_redirects_to_populated_original(self):
        self.assertIn("function redirectMarkedBlankDuplicate(next)", INDEX)
        self.assertIn("next.find(job=>job.id===current)||next[0]", INDEX)
        self.assertIn("job.title===originalTitle&&job.brief?.trim()", INDEX)
        self.assertIn("localStorage.setItem('zaoq-live-project',current)", INDEX)

    def test_qa_failure_offers_explicit_upstream_remediation_routes(self):
        self.assertGreaterEqual(INDEX.count("buttons('start-ui','退回 UI 设计'"), 3)
        self.assertGreaterEqual(INDEX.count("buttons('retry-production','退回素材制作'"), 4)
        self.assertGreaterEqual(INDEX.count("buttons('retry-development',developmentRetryLabel"), 2)
        self.assertIn("['qa','development'].includes(blockedProductionStage(job))", INDEX)
        self.assertIn("'修复素材尺寸并继续'", INDEX)
        self.assertIn("'补做九宫格分析'", INDEX)


if __name__ == "__main__":
    unittest.main()
