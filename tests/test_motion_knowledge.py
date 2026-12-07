import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
KNOWLEDGE = ROOT / "docs" / "motion-knowledge"


class MotionKnowledgeTests(unittest.TestCase):
    def test_catalog_is_structured_and_references_known_sources(self):
        sources = json.loads((KNOWLEDGE / "sources.json").read_text(encoding="utf-8"))
        patterns = json.loads((KNOWLEDGE / "patterns.json").read_text(encoding="utf-8"))
        source_ids = {item["id"] for item in sources["sources"]}
        pattern_ids = [item["id"] for item in patterns["patterns"]]

        self.assertGreaterEqual(len(source_ids), 10)
        self.assertGreaterEqual(len(pattern_ids), 30)
        self.assertEqual(len(pattern_ids), len(set(pattern_ids)))
        for item in patterns["patterns"]:
            for field in (
                "id", "name", "category", "purpose", "triggers", "genres",
                "intensity", "implementation", "durationMs", "reducedMotion", "sourceRefs",
            ):
                self.assertIn(field, item, f"{item.get('id')} missing {field}")
            self.assertTrue(item["sourceRefs"])
            self.assertTrue(set(item["sourceRefs"]).issubset(source_ids), item["id"])
            self.assertLessEqual(item["durationMs"][0], item["durationMs"][1])
            self.assertIn(item["intensity"], range(1, 6))

    def test_knowledge_documentation_exists(self):
        self.assertTrue((KNOWLEDGE / "README.md").is_file())
        self.assertTrue((KNOWLEDGE / "principles.md").is_file())


if __name__ == "__main__":
    unittest.main()
