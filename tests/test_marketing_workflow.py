import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app


class MarketingWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.original_db = app.DB
        app.DB = Path(self.temp.name) / "studio.sqlite3"
        self.addCleanup(setattr, app, "DB", self.original_db)
        self.root = Path(self.temp.name) / "project"
        prd = self.root / "01_product" / "prd" / "v0.1"
        prd.mkdir(parents=True)
        (prd / "PRD.md").write_text("# 测试游戏\n\n核心玩法是整理物品。", encoding="utf-8")
        app.write_json(prd / "approval.json", {"status": "approved"})
        marketing = self.root / "09_marketing" / "build-001"
        marketing.mkdir(parents=True)
        (marketing / "PROJECT-SUMMARY.md").write_text("# 项目总结\n最终构建已经通过试玩。", encoding="utf-8")
        (marketing / "CONTENT-SOURCE.md").write_text("# 内容资料\n只使用已确认事实。", encoding="utf-8")
        app.write_json(marketing / "handoff.json", {"build": "build-001", "files": []})
        with sqlite3.connect(app.DB) as db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                "a" * 32, "测试游戏", "", "", "", "", "done", "已验收", 1, "", 0, str(self.root),
            ))
            app.ensure_marketing_schema(db)

    def connection(self):
        db = sqlite3.connect(app.DB)
        db.row_factory = sqlite3.Row
        return db

    def create_task(self):
        with self.connection() as db:
            profiles = list(db.execute("SELECT * FROM marketing_profiles"))
            ids = {row["kind"]: row["id"] for row in profiles}
            return app.create_marketing_task(db, {
                "job_id": "a" * 32,
                "build": "build-001",
                "platform": "WECHAT",
                "objective": "项目开发复盘",
                "persona_id": ids["persona"],
                "audience_id": ids["audience"],
                "channel_id": ids["channel"],
                "instruction": "突出真实制作过程",
                "source_ids": [],
            })

    def test_schema_bootstraps_agents_profiles_and_skills(self):
        with self.connection() as db:
            payload = app.marketing_payload(db)
        self.assertEqual({item["code"] for item in payload["agents"]}, app.STUDIO_AGENT_CODES)
        self.assertEqual(len([item for item in payload["agents"] if item["domain"] == "GAME"]), 10)
        self.assertTrue(all(item["stage"] for item in payload["agents"]))
        self.assertEqual({item["kind"] for item in payload["profiles"]}, {"persona", "audience", "channel"})
        self.assertGreaterEqual(len(payload["skills"]), 15)
        self.assertEqual(payload["projects"][0]["build"], "build-001")

    def test_agent_center_versions_config_and_freezes_runtime_snapshot(self):
        with self.connection() as db:
            original = dict(db.execute(
                "SELECT * FROM marketing_agents WHERE code='ui-designer'"
            ).fetchone())
            saved = app.save_marketing_agent(db, {
                **original, "system_prompt": "只做经过批准的五页 UI。", "timeout_seconds": 4321,
                "default_model": "gpt-test", "enabled": True,
            })
            db.commit()
        self.assertEqual(saved["config_version"], original["config_version"] + 1)
        prompt, timeout, agent = app.studio_agent_execution(
            "ui-designer", "生成本轮页面。", self.root / "10_runs" / "agent-test",
        )
        self.assertEqual(timeout, 4321)
        self.assertEqual(agent["config_version"], saved["config_version"])
        self.assertEqual(
            app.studio_agent_args(["codex", "exec", "-"], agent),
            ["codex", "--model", "gpt-test", "exec", "-"],
        )
        self.assertIn("只做经过批准的五页 UI。", prompt)
        self.assertIn("五页 UI 与素材合同", prompt)
        snapshot = app.read_json(
            self.root / "10_runs" / "agent-test" / "agent-snapshot-ui-designer.json"
        )
        self.assertEqual(snapshot["agent"]["configVersion"], saved["config_version"])
        self.assertTrue(snapshot["skills"])

    def test_existing_agent_table_is_migrated_without_losing_custom_prompt(self):
        db = sqlite3.connect(":memory:")
        try:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE marketing_agents (
                code TEXT PRIMARY KEY, name TEXT NOT NULL, role_description TEXT NOT NULL,
                system_prompt TEXT NOT NULL, default_model TEXT, timeout_seconds INTEGER NOT NULL DEFAULT 300,
                max_attempts INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            )""")
            db.execute("INSERT INTO marketing_agents VALUES (?,?,?,?,?,?,?,?,?)", (
                "marketing-planner", "自定义策划", "自定义职责", "保留我的提示词", None, 300, 1, 1, "now",
            ))
            app.ensure_marketing_schema(db)
            row = db.execute(
                "SELECT system_prompt,domain,stage,config_version FROM marketing_agents WHERE code='marketing-planner'"
            ).fetchone()
            self.assertEqual(row["system_prompt"], "保留我的提示词")
            self.assertEqual((row["domain"], row["stage"], row["config_version"]), ("MARKETING", "运营策划", 1))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM marketing_agents").fetchone()[0], 12)
        finally:
            db.close()

    def test_task_snapshots_profiles_and_requires_approved_plan(self):
        task_id = self.create_task()
        input_dir = self.root / "09_marketing" / "build-001" / "input" / task_id
        self.assertTrue((input_dir / "persona-snapshot.json").is_file())
        self.assertTrue((input_dir / "audience-snapshot.json").is_file())
        with self.connection() as db:
            original_name = json.loads(db.execute(
                "SELECT profile_snapshot FROM marketing_tasks WHERE id=?", (task_id,)
            ).fetchone()[0])["persona"]["name"]
            db.execute("UPDATE marketing_profiles SET name='Changed later' WHERE kind='persona'")
            _, _, profiles = app.marketing_task_context(db, task_id)
            self.assertEqual(profiles["persona"]["name"], original_name)
            # Directly setting the state proves the artifact gate is independent of status.
            db.execute("UPDATE marketing_tasks SET status='PLAN_APPROVED' WHERE id=?", (task_id,))
        with mock.patch.object(app, "codex_executable", return_value="codex"):
            with self.assertRaisesRegex(ValueError, "先批准"):
                app.run_marketing_agent(task_id, "ARTICLE")

    def test_plan_then_article_keeps_versions_and_evidence(self):
        task_id = self.create_task()

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            if "-o" not in args:
                return
            target = Path(folder) / args[args.index("-o") + 1]
            if "plan" in Path(folder).parts:
                result = {
                    "title": "测试游戏运营策划",
                    "positioning": "展示真实制作过程",
                    "audience_insight": "玩家关心玩法和画面变化",
                    "core_message": "小游戏经过完整验收",
                    "topics": [{
                        "id": "topic-001", "title": "一款整理小游戏怎样做出来",
                        "angle": "从制作过程切入", "why_for_audience": "能看到具体变化",
                        "outline": ["玩法目标", "UI 与素材", "最终验收"],
                        "cover_direction": "使用最终游戏页",
                        "evidence_ids": [app.marketing_source_catalog({"root": str(self.root), "attempt": 1})[0]["id"], "invalid"],
                        "risk_notes": [],
                    }, {
                        "id": "topic-002", "title": "UI 定稿之后发生了什么", "angle": "视觉迭代",
                        "why_for_audience": "理解制作细节", "outline": ["定稿", "接入", "验证"],
                        "cover_direction": "使用 UI 图", "evidence_ids": [], "risk_notes": ["资料不足"],
                    }, {
                        "id": "topic-003", "title": "最终验收看什么", "angle": "测试过程",
                        "why_for_audience": "了解品质要求", "outline": ["启动", "操作", "结论"],
                        "cover_direction": "使用验收截图", "evidence_ids": [], "risk_notes": [],
                    }],
                }
            else:
                result = {
                    "title": "一款整理小游戏怎样做出来",
                    "title_candidates": ["一款整理小游戏怎样做出来", "从玩法到验收", "小游戏制作记录"],
                    "summary": "记录真实制作过程", "body": "## 从玩法开始\n\n这是经过验收的小游戏。",
                    "cover_copy": "从玩法到验收", "tags": ["小游戏", "开发记录"],
                    "image_suggestions": ["使用最终游戏页"], "evidence_ids": [],
                }
            target.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

        with mock.patch.object(app, "codex_executable", return_value="codex"), mock.patch.object(app, "run_command", side_effect=fake_run):
            app.run_marketing_agent(task_id, "PLAN")
            with self.connection() as db:
                task = db.execute("SELECT * FROM marketing_tasks WHERE id=?", (task_id,)).fetchone()
                self.assertEqual(task["status"], "PLAN_REVIEW")
                artifact = db.execute("SELECT * FROM marketing_artifacts WHERE task_id=? AND type='PLAN'", (task_id,)).fetchone()
                plan = json.loads(artifact["data"])
                self.assertEqual(len(plan["topics"][0]["evidence_ids"]), 1)
                app.review_marketing_task(db, {"task_id": task_id, "action": "approve_plan", "topic_id": "topic-001"})
            app.run_marketing_agent(task_id, "ARTICLE")
            with self.connection() as db:
                task = db.execute("SELECT * FROM marketing_tasks WHERE id=?", (task_id,)).fetchone()
                self.assertEqual(task["status"], "ARTICLE_REVIEW")
                app.review_marketing_task(db, {"task_id": task_id, "action": "approve_article"})
                task = db.execute("SELECT * FROM marketing_tasks WHERE id=?", (task_id,)).fetchone()
                self.assertEqual(task["status"], "COMPLETED")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM marketing_runs WHERE task_id=?", (task_id,)).fetchone()[0], 2)
        self.assertTrue((self.root / "09_marketing" / "build-001" / "planning" / "v001" / "marketing-plan.md").is_file())
        self.assertTrue((self.root / "09_marketing" / "build-001" / "articles" / "v001" / "article.md").is_file())


if __name__ == "__main__":
    unittest.main()
