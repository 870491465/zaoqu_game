import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import gameplay_qa


def sample_plan():
    return {
        "schema": 1,
        **{
            outcome: {"seed": 17, "level": "1", "steps": [
                {"input": "key", "key": "Enter", "phase": "playing"},
                {"input": "tap", "x": 0.4, "y": 0.6, "phase": "playing", "minMoves": 1},
                {"input": "wait", "phase": outcome, "minMoves": 1},
            ]}
            for outcome in gameplay_qa.OUTCOMES
        },
    }


class GameplayQaTests(unittest.TestCase):
    def test_plan_requires_measurable_input_and_both_terminal_outcomes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "playtest.json"
            plan = sample_plan()
            path.write_text(json.dumps(plan), encoding="utf-8")
            self.assertEqual(gameplay_qa.load_plan(path), plan)
            plan["win"]["steps"][1]["minMoves"] = 0
            path.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "win"):
                gameplay_qa.load_plan(path)
            plan = sample_plan()
            plan["loss"]["steps"][-1]["phase"] = "win"
            path.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "loss"):
                gameplay_qa.load_plan(path)

    def test_approval_rejects_old_report_or_changed_config_for_new_builds(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            row = {"root": str(root), "attempt": 2}
            run, _, _, qa = app.folders(row)
            app.require_gameplay_regression(row)
            plan = sample_plan()
            app.write_json(run / "gameplay-regression-required.json", {"schema": 1})
            app.write_json(run / "gameplay-regression-plan.json", plan)
            report = {"status": "passed", "build": run.name, "levelVersion": "v0.1",
                      "levelSha256": "approved-hash", "planSha256": gameplay_qa.plan_digest(plan),
                      "cases": {"win": {"passed": True}, "loss": {"passed": True}}}
            qa.mkdir(parents=True)
            for name in gameplay_qa.EVIDENCE[1:]:
                (qa / name).touch()
            with patch.object(app, "approved_level_version", return_value="v0.1"), \
                    patch.object(app, "file_record", return_value={"sha256": "approved-hash"}) as level:
                app.write_json(qa / "gameplay-regression.json", {**report, "build": "build-001"})
                with self.assertRaises(ValueError):
                    app.require_gameplay_regression(row)
                app.write_json(qa / "gameplay-regression.json", report)
                app.require_gameplay_regression(row)
                level.return_value = {"sha256": "changed-hash"}
                with self.assertRaises(ValueError):
                    app.require_gameplay_regression(row)
