import os
import shutil
import tempfile
import unittest
from pathlib import Path


MODULE_DATA = Path(tempfile.mkdtemp(prefix="zaoq-level-module-test-"))
os.environ.setdefault("STUDIO_DATA", str(MODULE_DATA))

import app  # noqa: E402


class IncrementalLevelDesignTests(unittest.TestCase):
    def test_initial_plan_requires_initial_change_type(self):
        plan = {"levels": [{"id": 1, "acceptance": ["pass"]}]}
        change = {
            "changeType": "initial", "preservedLevelIds": [], "addedLevelIds": [1],
            "modifiedLevelIds": [], "requiredUiChanges": [], "requiredAssetChanges": [],
        }
        self.assertEqual(app.level_continuity_errors(None, plan, change), [])

    def test_extension_preserves_existing_levels_and_adds_only_new_ids(self):
        first = {"id": 1, "goal": "learn", "acceptance": ["pass"]}
        previous = {"levels": [first]}
        current = {"levels": [dict(first), {"id": 2, "goal": "challenge", "acceptance": ["pass"]}]}
        change = {
            "changeType": "extension", "preservedLevelIds": [1], "addedLevelIds": [2],
            "modifiedLevelIds": [], "requiredUiChanges": [], "requiredAssetChanges": [],
        }
        self.assertEqual(app.level_continuity_errors(previous, current, change), [])

    def test_extension_rejects_silent_rewrite_or_deletion(self):
        previous = {"levels": [{"id": 1, "goal": "learn"}, {"id": 2, "goal": "practice"}]}
        current = {"levels": [{"id": 1, "goal": "replaced"}, {"id": 3, "goal": "new"}]}
        change = {
            "changeType": "extension", "preservedLevelIds": [1, 2], "addedLevelIds": [3],
            "modifiedLevelIds": [], "requiredUiChanges": [], "requiredAssetChanges": [],
        }
        errors = app.level_continuity_errors(previous, current, change)
        self.assertTrue(any("删除" in error for error in errors))
        self.assertTrue(any("改写" in error for error in errors))


def tearDownModule():
    shutil.rmtree(MODULE_DATA, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
