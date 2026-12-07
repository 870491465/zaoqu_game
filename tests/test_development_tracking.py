import binascii
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from PIL import Image


MODULE_DATA = Path(tempfile.mkdtemp(prefix="zaoq-module-test-"))
os.environ["STUDIO_DATA"] = str(MODULE_DATA)

import app  # noqa: E402


def write_required_assets(path, *filenames):
    app.write_json(path, {
        "schema": 1,
        "assets": [{
            "id": Path(filename).stem,
            "filename": filename,
            "delivery": "file",
            "source": "both",
            "required": True,
            "notes": "test fixture",
        } for filename in filenames],
    })


def approve_ui_page_semantics(screens, page_map, run, workspace):
    review = {
        "passed": True, "homeIsMenu": True, "levelSelectIsUsable": True,
        "gameplayIsPlayable": True,
        "resultPagesAreDistinct": True, "visualLanguageConsistent": True,
        "summary": "page roles are distinct", "defects": [],
    }
    app.write_json(Path(run) / "ui-page-review.json", review)
    return review


def tearDownModule():
    shutil.rmtree(MODULE_DATA, ignore_errors=True)


class DevelopmentTrackingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="zaoq-project-test-")
        root = Path(self.temp.name)
        (root / "01_product/prd/v0.1").mkdir(parents=True)
        (root / "01_product/levels/v0.1").mkdir(parents=True)
        (root / "10_runs/level/v0.1").mkdir(parents=True)
        (root / "02_ui/v0.1/screens").mkdir(parents=True)
        (root / "03_assets/v0.1").mkdir(parents=True)
        (root / "04_motion").mkdir()
        (root / "05_audio").mkdir()
        (root / "01_product/prd/v0.1/PRD.md").write_text("# Test game", encoding="utf-8")
        app.write_json(root / "01_product/prd/v0.1/approval.json", {"status": "approved"})
        (root / "01_product/levels/v0.1/LEVEL-DESIGN.md").write_text("# Levels", encoding="utf-8")
        app.write_json(root / "01_product/levels/v0.1/level-plan.json", {
            "schema": 1, "levels": [{"id": 1, "acceptance": ["playable"]}],
        })
        app.write_json(root / "01_product/levels/v0.1/level-change-plan.json", {
            "schema": 1, "changeType": "initial", "preservedLevelIds": [],
            "addedLevelIds": [1], "modifiedLevelIds": [],
            "requiredUiChanges": [], "requiredAssetChanges": [],
        })
        app.write_json(root / "10_runs/level/v0.1/main-review-level.json", {"result": "通过"})
        design = root / "02_ui/v0.1/screens/approved-ui.png"
        design.write_bytes(b"png")
        app.write_json(root / "02_ui/v0.1/approval.json", {"status": "approved"})
        (root / "03_assets/v0.1/player.png").write_bytes(b"asset")
        self.row = {
            "id": "a" * 32, "title": "Test", "attempt": 1, "root": str(root),
            "brief": "# Test game", "design": str(design), "feedback": "",
            "status": "queued", "note": "等待执行",
        }

    def tearDown(self):
        self.temp.cleanup()

    def test_read_json_accepts_utf8_bom_from_windows_tools(self):
        path = Path(self.temp.name) / "powershell-output.json"
        path.write_text('{"schema":1,"assets":[]}', encoding="utf-8-sig")
        self.assertEqual(app.read_json(path)["schema"], 1)

    def test_reset_ui_asset_qa_output_removes_stale_generated_checks(self):
        workspace = Path(self.temp.name) / "workspace"
        output = workspace / "asset-qa-output"
        (output / "assembly").mkdir(parents=True)
        (output / "qa_report.py").write_text("hard-coded defect", encoding="utf-8")
        (output / "assembly" / "start.png").write_bytes(b"stale")

        app.reset_ui_asset_qa_output(output, workspace)

        self.assertTrue(output.is_dir())
        self.assertEqual(list(output.iterdir()), [])
        with self.assertRaises(ValueError):
            app.reset_ui_asset_qa_output(workspace / "art-output", workspace)

    def test_run_and_review_artifacts_are_versioned(self):
        manifest = app.save_input_manifest(self.row)
        self.assertEqual([item["kind"] for item in manifest["files"]], [
            "prd", "approval", "level_design", "level_plan", "level_change_plan", "approved_ui", "art",
        ])
        self.assertIn("动画", manifest["missing_optional_inputs"])

        run = app.record_run(self.row, "develop", "implemented", "passed", summary="done")
        self.assertEqual(run["task_id"], f"{self.row['id']}:development:build-001")

        run_dir, engine, build, qa = app.folders(self.row)
        self.assertEqual(engine, Path(self.row["root"]) / "06_cocos/game")
        (build / "game").mkdir(parents=True)
        (build / "game/index.html").write_text("game", encoding="utf-8")
        qa.mkdir(parents=True)
        (qa / "test.log").write_text("passed", encoding="utf-8")
        app.write_json(run_dir / "result.json", {"summary": "done"})
        report = app.save_review(self.row, "待用户决策", "ready")
        self.assertIn("07_builds/build-001/web/game/index.html", report["evidence"])

        summary = app.attempt_summary(self.row, 1)
        self.assertTrue(summary["playable"])
        self.assertIn("input-manifest.json", summary["files"])
        self.assertEqual(summary["review"]["result"], "待用户决策")

    def test_development_workspace_is_reused_and_legacy_workspace_is_migrated_once(self):
        root = Path(self.row["root"])
        template = root / "template"
        (template / "assets").mkdir(parents=True)
        (template / "settings").mkdir()
        self.row["project"] = str(template)
        workspace = root / "06_cocos/game"

        self.assertEqual(app.prepare_development_workspace(self.row, workspace), "template")
        marker = workspace / "assets/keep.ts"
        marker.write_text("keep", encoding="utf-8")
        self.assertEqual(app.prepare_development_workspace(self.row, workspace), "reused")
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

        shutil.rmtree(workspace)
        legacy = root / "06_cocos/build-003/game"
        (legacy / "assets").mkdir(parents=True)
        (legacy / "settings").mkdir()
        (legacy / "assets/legacy.ts").write_text("latest", encoding="utf-8")
        self.assertEqual(app.prepare_development_workspace(self.row, workspace), "migrated:build-003")
        self.assertTrue((workspace / "assets/legacy.ts").is_file())
        self.assertFalse(legacy.exists())

    def test_prd_versions_are_returned_newest_first_for_inline_preview(self):
        root = Path(self.row["root"])
        revised = root / "01_product/prd/v0.2"
        revised.mkdir(parents=True)
        (revised / "PRD.md").write_text("# Revised game", encoding="utf-8")
        app.write_json(revised / "approval.json", {
            "status": "approved", "change_summary": "Simplify the loop",
        })

        versions = app.prd_versions(self.row)

        self.assertEqual([item["version"] for item in versions], ["v0.2", "v0.1"])
        self.assertEqual(versions[0]["brief"], "# Revised game")
        self.assertEqual(versions[0]["changeSummary"], "Simplify the loop")

    def test_conversations_are_bound_to_artifact_version_and_target(self):
        app.append_conversation(
            self.row, "ui", "v0.1", "gameplay", "user", "Make the target area clearer.",
        )
        app.append_conversation(
            self.row, "ui", "v0.1", "gameplay", "agent", "Feedback recorded.",
        )

        records = app.conversations(self.row)

        self.assertEqual(len(records), 2)
        self.assertTrue(all(item["version"] == "v0.1" for item in records))
        self.assertTrue(all(item["target"] == "gameplay" for item in records))

    def test_conversation_reference_image_is_copied_into_project_log(self):
        source = Path(self.temp.name) / "reference.png"
        source.write_bytes(b"reference image")

        staged = app.stage_conversation_attachment(self.row, str(source))

        self.assertTrue(staged.is_file())
        self.assertTrue(staged.is_relative_to(Path(self.row["root"]) / "10_runs/conversations/assets"))
        self.assertEqual(staged.read_bytes(), b"reference image")

    def test_single_asset_repair_preserves_original_and_creates_revision(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        source = production / "item_blanket.png"
        source.write_bytes(b"original-image")
        reference = root / "repair-reference.png"
        reference.write_bytes(b"reference-image")
        staged = app.stage_conversation_attachment(self.row, str(reference))
        attachment = staged.relative_to(root).as_posix()

        request = app.queue_asset_repair(
            self.row, "item_blanket", "补全被裁掉的流苏并保持透明背景", attachment,
            "local-inpaint",
        )

        self.assertEqual(request["assetId"], "item_blanket")
        self.assertEqual(request["repairMethod"], "local-inpaint")
        self.assertEqual(request["repairMethodLabel"], "局部补绘")
        self.assertEqual(app.next_asset_revision(self.row, "v0.1"), "r001")
        prompts = []

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            folder = Path(folder)
            if Path(args[0]).name.lower().startswith("codex"):
                prompts.append(prompt.decode("utf-8"))
                (folder / "item_blanket.png").write_bytes(b"repaired-image" * 20)
                (folder / "repair-report.md").write_text("repaired tassels", encoding="utf-8")
                app.write_json(folder / "result.json", {"summary": "repaired"})

        with patch.object(app, "codex_executable", return_value="codex.cmd"), \
                patch.object(app, "run_command", side_effect=fake_run), \
                patch.object(app, "validate_asset_repair_candidate", return_value={
                    "schema": 1, "passed": True, "sameDimensions": True,
                    "changedPixels": 10, "changedRatio": 0.01,
                }), \
                patch.object(app, "review_asset_repair_visual", side_effect=lambda *args: (
                    app.write_json(Path(args[5]) / "asset-repair-review.json", {
                        "passed": True, "requestSatisfied": True,
                        "unchangedRegionsPreserved": True, "artifactFree": True,
                        "summary": "passed", "defects": [],
                    }) or {
                        "passed": True, "requestSatisfied": True,
                        "unchangedRegionsPreserved": True, "artifactFree": True,
                        "summary": "passed", "defects": [],
                    }
                )), \
                patch.object(app, "generate_asset_overview", return_value={"assetCount": 1}), \
                patch.object(app, "set_job_status"), patch.object(app, "append_conversation"):
            app.repair_asset(self.row)

        revision = root / "03_assets/v0.1/revisions/r001"
        self.assertEqual((revision / "original.png").read_bytes(), b"original-image")
        self.assertEqual(source.read_bytes(), b"repaired-image" * 20)
        record = app.read_json(revision / "revision.json")
        self.assertEqual(record["assetId"], "item_blanket")
        self.assertEqual(record["repairMethod"], "local-inpaint")
        self.assertEqual(record["repairMethodLabel"], "局部补绘")
        self.assertEqual(record["status"], "pending_approval")
        self.assertNotEqual(record["originalSha256"], record["repairedSha256"])
        self.assertTrue((revision / "asset-repair-validation.json").is_file())
        self.assertTrue((revision / "asset-repair-review.json").is_file())
        self.assertFalse(app.asset_repair_queue_path(self.row, "v0.1").exists())
        self.assertIn("用户选择的修复方式是【局部补绘】", prompts[0])

    def test_asset_repair_rejects_unknown_method(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        (production / "item_blanket.png").write_bytes(b"original-image")

        with self.assertRaisesRegex(ValueError, "修复方式"):
            app.queue_asset_repair(
                self.row, "item_blanket", "修复边缘", repair_method="unknown",
            )

    def test_local_asset_repair_validation_uses_decoded_pixels_and_limits_scope(self):
        def png_chunk(name, payload):
            return (struct.pack(">I", len(payload)) + name + payload
                    + struct.pack(">I", binascii.crc32(name + payload) & 0xffffffff))

        def rgba_png(width, height, changed=()):
            changed = set(changed)
            rows = bytearray()
            for y in range(height):
                rows.append(0)
                for x in range(width):
                    rows.extend((120, 80, 40, 255) if (x, y) not in changed else (20, 10, 5, 255))
            ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
            return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr)
                    + png_chunk(b"IDAT", zlib.compress(bytes(rows))) + png_chunk(b"IEND", b""))

        root = Path(self.temp.name)
        original = root / "original.png"
        repaired = root / "repaired.png"
        original.write_bytes(rgba_png(10, 10))
        repaired.write_bytes(rgba_png(10, 10, {(5, 9)}))

        report = app.validate_asset_repair_candidate(original, repaired, "local-inpaint")

        self.assertEqual(report["changedPixels"], 1)
        self.assertEqual(report["diffBounds"], [5, 9, 5, 9])
        self.assertEqual(report["alphaChangedPixels"], 0)

        repaired.write_bytes(rgba_png(10, 10))
        with self.assertRaisesRegex(RuntimeError, "可见像素完全相同"):
            app.validate_asset_repair_candidate(original, repaired, "local-inpaint")

        repaired.write_bytes(rgba_png(10, 10, {(x, y) for x in range(10) for y in range(4)}))
        with self.assertRaisesRegex(RuntimeError, "35%"):
            app.validate_asset_repair_candidate(original, repaired, "local-inpaint")

    def test_independent_visual_review_rejects_unresolved_defect(self):
        root = Path(self.temp.name)
        original = root / "original.png"
        repaired = root / "repaired.png"
        original.write_bytes(b"before")
        repaired.write_bytes(b"after")
        run = root / "run"
        workspace = root / "workspace"
        run.mkdir()
        workspace.mkdir()

        def fake_review_command(args, folder, log, timeout, valid=(0,), prompt=None):
            output = Path(args[args.index("-o") + 1])
            app.write_json(output, {
                "passed": False,
                "requestSatisfied": False,
                "unchangedRegionsPreserved": True,
                "artifactFree": True,
                "summary": "bottom border is still missing",
                "defects": ["bottom border is still missing"],
            })

        request = {
            "message": "补齐底部横线",
            "repairMethod": "local-inpaint",
            "repairMethodLabel": "局部补绘",
        }
        with patch.object(app, "codex_executable", return_value="codex.cmd"), \
                patch.object(app, "run_command", side_effect=fake_review_command):
            with self.assertRaisesRegex(RuntimeError, "底部边框|bottom border"):
                app.review_asset_repair_visual(
                    self.row, original, repaired, request, run, workspace,
                )

    def test_failed_visual_review_never_overwrites_production_asset(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        source = production / "ui_card_base.png"
        source.write_bytes(b"original-production-asset")
        app.queue_asset_repair(
            self.row, "ui_card_base", "补齐底部横线", repair_method="local-inpaint",
        )

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            folder = Path(folder)
            if Path(args[0]).name.lower().startswith("codex"):
                (folder / "ui_card_base.png").write_bytes(b"bad-repair" * 20)
                (folder / "repair-report.md").write_text("candidate", encoding="utf-8")
                app.write_json(folder / "result.json", {"summary": "candidate"})

        with patch.object(app, "codex_executable", return_value="codex.cmd"), \
                patch.object(app, "run_command", side_effect=fake_run), \
                patch.object(app, "validate_asset_repair_candidate", return_value={
                    "schema": 1, "passed": True, "sameDimensions": True,
                    "changedPixels": 10, "changedRatio": 0.01,
                }), \
                patch.object(app, "review_asset_repair_visual", side_effect=RuntimeError(
                    "返修视觉验收未通过：底部横线仍缺失",
                )), \
                patch.object(app, "set_job_status"):
            with self.assertRaisesRegex(RuntimeError, "底部横线仍缺失"):
                app.repair_asset(self.row)

        self.assertEqual(source.read_bytes(), b"original-production-asset")
        self.assertTrue(app.asset_repair_queue_path(self.row, "v0.1").is_file())

    def test_asset_repair_visual_contract_failure_never_overwrites_production_asset(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        source = production / "ui_card_base.png"
        source.write_bytes(b"original-production-asset")
        app.write_json(production / "required-assets.json", {"schema": 1, "assets": [{
            "id": "ui_card_base", "filename": source.name,
            "delivery": "file", "source": "ui", "required": True,
            "notes": "nine-slice card base",
        }]})
        app.queue_asset_repair(
            self.row, "ui_card_base", "repair both rounded caps", repair_method="local-inpaint",
        )

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            folder = Path(folder)
            if Path(args[0]).name.lower().startswith("codex"):
                (folder / "ui_card_base.png").write_bytes(b"bad-repair" * 20)
                (folder / "repair-report.md").write_text("candidate", encoding="utf-8")
                app.write_json(folder / "result.json", {"summary": "candidate"})

        with patch.object(app, "codex_executable", return_value="codex.cmd"), \
                patch.object(app, "run_command", side_effect=fake_run), \
                patch.object(app, "validate_asset_repair_candidate", return_value={
                    "schema": 1, "passed": True, "sameDimensions": True,
                    "changedPixels": 10, "changedRatio": 0.01,
                }), \
                patch.object(app, "required_asset_visual_errors", return_value=[
                    "ui_card_base.png: nine-slice cap profiles are asymmetric and may be clipped",
                ]), patch.object(app, "set_job_status"):
            with self.assertRaisesRegex(RuntimeError, "visual contract"):
                app.repair_asset(self.row)

        self.assertEqual(source.read_bytes(), b"original-production-asset")
        self.assertTrue(app.asset_repair_queue_path(self.row, "v0.1").is_file())

    def test_project_summary_covers_history_feedback_and_final_build(self):
        app.append_conversation(
            self.row, "product", "v0.1", "prd", "user", "Reduce the number of categories.",
        )
        summary = app.generate_project_summary(self.row, [{
            "time": 1, "status": "done", "note": "Final acceptance passed",
        }])

        target = Path(self.row["root"]) / "09_marketing/build-001/PROJECT-SUMMARY.md"
        self.assertTrue(target.is_file())
        self.assertTrue((target.parent / "PROJECT-ARCHIVE.json").is_file())
        self.assertTrue((target.parent / "CONTENT-SOURCE.md").is_file())
        self.assertTrue((Path(self.row["root"]) / "10_runs/project-archive.json").is_file())
        self.assertIn("build-001", summary)
        self.assertIn("Reduce the number of categories", summary)
        self.assertIn("Final acceptance passed", summary)
        content_source = (target.parent / "CONTENT-SOURCE.md").read_text(encoding="utf-8")
        self.assertIn("运营内容资料包", content_source)
        self.assertIn("不虚构开发步骤", content_source)

    def test_approved_production_assets_are_staged_and_usage_is_validated(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        (production / "item_fork.png").write_bytes(b"fork-art")
        (production / "legacy_unused.png").write_bytes(b"stale-art")
        (production / "art-report.md").write_text("report", encoding="utf-8")
        app.write_json(production / "required-assets.json", {
            "schema": 1,
            "assets": [{
                "id": "item_fork", "filename": "item_fork.png",
                "delivery": "file", "required": True, "renderMode": "sprite",
            }],
        })
        run = app.production_run_path(self.row, "v0.1")
        app.write_json(run / "approval.json", {"status": "approved"})
        workspace = root / "development-workspace"
        production_input = workspace / "production-input"

        manifest = app.stage_development_assets(self.row, production_input)

        self.assertEqual([item["assetId"] for item in manifest["assets"]], ["item_fork"])
        self.assertTrue((production_input / "art-assets/item_fork.png").is_file())
        self.assertFalse((production_input / "art-assets/legacy_unused.png").exists())
        self.assertFalse((production_input / "art-assets/art-report.md").exists())
        destination = workspace / "assets/game/art/resources/item_fork.png"
        destination.parent.mkdir(parents=True)
        shutil.copy2(production / "item_fork.png", destination)
        app.write_json(workspace / "assets/game/art/art-usage.json", {
            "schema": 1,
            "assets": [{
                "assetId": "item_fork", "status": "used",
                "destination": "assets/game/art/resources/item_fork.png",
                "renderMode": "sprite", "fitMode": "native", "preserveAspect": True,
                "displaySize": {"width": 100, "height": 100},
                "usedBy": ["GameData"], "reason": "",
            }],
        })

        report = app.validate_development_asset_usage(manifest, workspace)

        self.assertTrue(report["passed"])
        self.assertEqual(report["used"], 1)

    def test_decorative_text_asset_must_use_contract_survives_development_staging(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        (production / "ui_result_win_title_art.png").write_bytes(b"decorative-title")
        app.write_json(production / "required-assets.json", {
            "schema": 1,
            "assets": [{
                "id": "ui_result_win_title_art",
                "filename": "ui_result_win_title_art.png",
                "delivery": "file",
                "source": "ui",
                "required": True,
                "mustUse": True,
                "renderMode": "sprite",
                "nineSlice": None,
            }],
        })
        app.write_json(app.production_run_path(self.row, "v0.1") / "approval.json", {
            "status": "approved",
        })
        workspace = root / "development-workspace"
        manifest = app.stage_development_assets(self.row, workspace / "production-input")

        self.assertTrue(manifest["assets"][0]["mustUse"])
        app.write_json(workspace / "assets/game/art/art-usage.json", {
            "schema": 1,
            "assets": [{
                "assetId": "ui_result_win_title_art",
                "status": "unused",
                "reason": "replaced with system font",
            }],
        })

        report = app.validate_development_asset_usage(manifest, workspace)

        self.assertFalse(report["passed"])
        self.assertTrue(any("强制使用素材" in defect for defect in report["defects"]))

    def test_legacy_nine_slice_notes_are_normalized_for_development(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        modal = production / "modal_win.png"
        modal.write_bytes(
            b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"
            + (225).to_bytes(4, "big") + (253).to_bytes(4, "big")
        )
        legacy = {
            "schema": 1,
            "assets": [{
                "id": "modal_win", "filename": "modal_win.png",
                "delivery": "file", "source": "both", "required": True,
                "notes": "成功无字九宫格面板。",
                "renderMode": "sprite", "nineSlice": None,
            }],
        }
        app.write_json(root / "02_ui/v0.1/required-assets.json", legacy)
        app.write_json(app.production_run_path(self.row, "v0.1") / "approval.json", {
            "status": "approved",
        })
        self.assertIsNone(app.approved_production_version(self.row))
        render_mode, insets = app.normalized_render_contract(
            "modal_win", legacy["assets"][0], (225, 253),
        )
        self.assertEqual(render_mode, "nine-slice")
        self.assertEqual(insets, {
            "left": 45, "right": 45, "top": 45, "bottom": 45,
        })

    def test_gameplay_item_cannot_be_marked_unused(self):
        workspace = Path(self.row["root"]) / "development-workspace"
        manifest = {"assets": [{
            "assetId": "item_spoon", "sha256": "unused", "mustUse": True,
        }]}
        app.write_json(workspace / "assets/game/art/art-usage.json", {
            "assets": [{
                "assetId": "item_spoon", "status": "unused",
                "destination": "", "usedBy": [], "reason": "not needed",
            }],
        })

        report = app.validate_development_asset_usage(manifest, workspace)

        self.assertFalse(report["passed"])
        self.assertTrue(any("不能标记为未使用" in defect for defect in report["defects"]))

    def test_formal_asset_cannot_be_replaced_by_program_drawing(self):
        workspace = Path(self.row["root"]) / "development-workspace"
        manifest = {"assets": [{
            "assetId": "tray_slot", "sha256": "unused", "mustUse": False,
            "delivery": "file", "required": True,
        }]}
        app.write_json(workspace / "assets/game/art/art-usage.json", {
            "assets": [{
                "assetId": "tray_slot", "status": "unused",
                "destination": "", "usedBy": [], "reason": "改用程序绘制格子",
            }],
        })

        report = app.validate_development_asset_usage(manifest, workspace)

        self.assertFalse(report["passed"])
        self.assertTrue(any("不得以程序绘制替代" in defect for defect in report["defects"]))

    def test_sprite_usage_requires_aspect_preserving_render_contract(self):
        workspace = Path(self.row["root"]) / "development-workspace"
        destination = workspace / "assets/game/art/resources/ui_panel.png"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"panel")
        manifest = {"assets": [{
            "assetId": "ui_panel", "sha256": app.hashlib.sha256(b"panel").hexdigest(),
            "mustUse": False, "delivery": "file", "required": True,
            "sourceAspectRatio": 2.0,
        }]}
        app.write_json(workspace / "assets/game/art/art-usage.json", {
            "assets": [{
                "assetId": "ui_panel", "status": "used",
                "destination": "assets/game/art/resources/ui_panel.png",
                "renderMode": "sprite", "fitMode": "native", "preserveAspect": False,
                "displaySize": {"width": 100, "height": 100},
                "usedBy": ["HUD"], "reason": "",
            }],
        })

        report = app.validate_development_asset_usage(manifest, workspace)

        self.assertFalse(report["passed"])
        self.assertTrue(any("保持原图比例" in defect for defect in report["defects"]))
        self.assertTrue(any("显示尺寸改变了原图比例" in defect for defect in report["defects"]))

    def test_nine_slice_usage_must_match_approved_contract(self):
        workspace = Path(self.row["root"]) / "development-workspace"
        destination = workspace / "assets/game/art/resources/ui_panel.png"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"panel")
        insets = {"left": 24, "right": 24, "top": 20, "bottom": 20}
        manifest = {"assets": [{
            "assetId": "ui_panel", "sha256": app.hashlib.sha256(b"panel").hexdigest(),
            "mustUse": False, "delivery": "file", "required": True,
            "renderMode": "nine-slice", "nineSlice": insets,
        }]}
        usage_path = workspace / "assets/game/art/art-usage.json"
        app.write_json(usage_path, {"assets": [{
            "assetId": "ui_panel", "status": "used",
            "destination": "assets/game/art/resources/ui_panel.png",
            "renderMode": "sprite", "fitMode": "native", "preserveAspect": True,
            "displaySize": {"width": 200, "height": 100}, "usedBy": ["HUD"],
        }]})
        report = app.validate_development_asset_usage(manifest, workspace)
        self.assertFalse(report["passed"])
        self.assertTrue(any("approved asset contract" in defect for defect in report["defects"]))

        app.write_json(usage_path, {"assets": [{
            "assetId": "ui_panel", "status": "used",
            "destination": "assets/game/art/resources/ui_panel.png",
            "renderMode": "nine-slice", "nineSlice": insets,
            "displaySize": {"width": 200, "height": 100}, "usedBy": ["HUD"],
        }]})
        self.assertTrue(app.validate_development_asset_usage(manifest, workspace)["passed"])

    def test_environment_report_explains_template_requirements(self):
        base = Path(self.temp.name)
        project = base / "template"
        (project / "assets").mkdir(parents=True)
        (project / "settings").mkdir()
        cocos = base / "CocosCreator.exe"
        cocos.write_bytes(b"exe")
        body = {
            "root": str(base / "projects"), "project": str(project), "cocos": str(cocos),
            "git": "https://github.com/example/games.git",
        }

        with patch.object(app.shutil, "which", return_value="C:\\tools\\codex.exe"):
            report = app.environment_report(body)
        self.assertTrue(report["ok"])

        with patch.object(app.shutil, "which", return_value="C:\\tools\\codex.exe"):
            report = app.environment_report({key: value for key, value in body.items() if key != "git"})
        self.assertFalse(next(item["ok"] for item in report["checks"] if item["key"] == "git"))

        (project / "assets").rmdir()
        with patch.object(app.shutil, "which", return_value="C:\\tools\\codex.exe"):
            report = app.environment_report(body)
        self.assertFalse(report["ok"])
        self.assertIn("缺少 assets", next(item["detail"] for item in report["checks"] if item["key"] == "assets"))

    def test_environment_report_rejects_dashboard_executable(self):
        base = Path(self.temp.name)
        project = base / "template"
        (project / "assets").mkdir(parents=True)
        (project / "settings").mkdir()
        dashboard = base / "CocosDashboard.exe"
        dashboard.write_bytes(b"exe")
        body = {"root": str(base / "projects"), "project": str(project), "cocos": str(dashboard)}

        with patch.object(app.shutil, "which", return_value="C:\\tools\\codex.exe"):
            report = app.environment_report(body)
        check = next(item for item in report["checks"] if item["key"] == "cocos")
        self.assertFalse(check["ok"])
        self.assertIn("Cocos Dashboard", check["detail"])

    def test_environment_report_rejects_invalid_git_remote(self):
        base = Path(self.temp.name)
        project = base / "template"
        (project / "assets").mkdir(parents=True)
        (project / "settings").mkdir()
        cocos = base / "CocosCreator.exe"
        cocos.write_bytes(b"exe")
        body = {
            "root": str(base / "projects"), "project": str(project),
            "cocos": str(cocos), "git": "https://example.com/not-github",
        }
        with patch.object(app.shutil, "which", side_effect=lambda name: f"C:\\tools\\{name}.exe"):
            report = app.environment_report(body)
        git_check = next(item for item in report["checks"] if item["key"] == "git")
        self.assertFalse(git_check["ok"])

    def test_reference_audio_library_is_validated_and_configurable(self):
        base = Path(self.temp.name)
        library = base / "audio-library"
        (library / "音频").mkdir(parents=True)
        for name in ("README.md", "音效逐条说明.md", "来源索引.md"):
            (library / name).write_text(name, encoding="utf-8")
        settings = base / "settings.json"
        app.write_json(settings, {"audioLibrary": str(library)})

        with patch.object(app, "SETTINGS", settings):
            self.assertEqual(app.configured_reference_audio_library(), library.resolve())

    def test_game_design_library_is_validated_classified_and_bundled(self):
        base = Path(self.temp.name)
        library = base / "design-library"
        category = library / "03 消除类"
        for area in ("关卡设计", "动效"):
            folder = category / area
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "README.md").write_text(f"# 消除类{area}", encoding="utf-8")
            (folder / "样例.md").write_text("槽位、三消、入槽和结算反馈。", encoding="utf-8")
        (library / "README.md").write_text("# 按游戏类别资料库", encoding="utf-8")
        settings = base / "settings.json"
        app.write_json(settings, {"gameDesignLibrary": str(library)})

        with patch.object(app, "SETTINGS", settings):
            self.assertEqual(app.configured_game_design_library(), library.resolve())
        self.assertEqual(app.classify_game_design_category("槽位三消收纳游戏", library), "03 消除类")
        destination = base / "bundle"
        manifest = app.prepare_game_design_reference(
            library, "槽位三消收纳游戏", destination, "关卡设计",
        )
        self.assertEqual(manifest["category"], "03 消除类")
        self.assertTrue((destination / "library.json").is_file())
        self.assertTrue((destination / "documents/关卡设计-样例.md").is_file())

    def test_environment_report_rejects_incomplete_game_design_library(self):
        base = Path(self.temp.name)
        project = base / "template"
        (project / "assets").mkdir(parents=True)
        (project / "settings").mkdir()
        cocos = base / "CocosCreator.exe"
        cocos.write_bytes(b"exe")
        library = base / "design-library"
        (library / "03 消除类/关卡设计").mkdir(parents=True)
        (library / "README.md").write_text("library", encoding="utf-8")
        (library / "03 消除类/关卡设计/README.md").write_text("levels", encoding="utf-8")
        body = {
            "root": str(base / "projects"), "project": str(project), "cocos": str(cocos),
            "gameDesignLibrary": str(library),
        }
        with patch.object(app.shutil, "which", side_effect=lambda name: f"C:\\tools\\{name}.exe"):
            report = app.environment_report(body)
        check = next(item for item in report["checks"] if item["key"] == "gameDesignLibrary")
        self.assertFalse(check["ok"])
        self.assertIn("动效/README.md", check["detail"])

    def test_kit_normalization_preserves_a_conflicting_source_reference(self):
        output = Path(self.temp.name) / "audio-output"
        event = {"id": "click", "baseTrack": "btn_click.mp3",
                 "sourceMaster": str(app.DEFAULT_AUDIO_KIT / "popup_open.mp3")}
        source = {"events": [event]}
        normalized = app.normalize_default_audio_references(source, app.DEFAULT_AUDIO_KIT, output)
        self.assertEqual(normalized, source)
        self.assertTrue(any("sourceMaster" in error for error in
                            app.default_audio_event_errors(normalized, app.DEFAULT_AUDIO_KIT, output)))

    def test_audio_contract_accepts_copied_reference_library_master(self):
        base = Path(self.temp.name) / "audio-output"
        master = base / "library-sources" / "S021.mp3"
        master.parent.mkdir(parents=True)
        master.write_bytes(b"audio")
        events = {"events": [{
            "id": "ui_click",
            "sourceMaster": "library-sources/S021.mp3",
            "libraryRelativePath": "音频/按钮/S021.mp3",
            "license": "source project authorization recorded",
            "adaptationReason": "short and clear on mobile",
            "transform": {
                "pitchSemitones": 1, "playbackRate": 1.02, "gainDb": -3,
                "trimStartMs": 0, "maxDurationMs": 120, "fadeOutMs": 20,
            },
        }]}

        self.assertEqual(
            app.default_audio_event_errors(events, app.DEFAULT_AUDIO_KIT, base),
            [],
        )

    def test_configured_codex_launcher_has_priority(self):
        launcher = Path(self.temp.name) / "codex.cmd"
        launcher.write_text("@echo off", encoding="utf-8")
        with patch.dict(os.environ, {"STUDIO_CODEX": str(launcher)}):
            self.assertEqual(app.codex_executable(), str(launcher.resolve()))

    def test_path_picker_rejects_unknown_kind_before_opening_dialog(self):
        with self.assertRaisesRegex(ValueError, "不支持"):
            app.pick_local_path("unknown")

    def test_timeout_message_does_not_expose_raw_command(self):
        error = subprocess.TimeoutExpired(["codex", "exec", "-"], 3600)
        note = app.public_failure_note("develop", error)
        self.assertIn("开发 Agent 执行超时", note)
        self.assertNotIn("Command", note)

    def test_proposal_timeout_explains_codex_connection_failure(self):
        data = Path(self.temp.name) / "data"

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            if Path(args[0]).name.lower().startswith("codex"):
                Path(log).write_text("failed to connect: UnknownIssuer", encoding="utf-8")
                raise subprocess.TimeoutExpired(args, timeout)

        with patch.object(app, "DATA", data), patch.object(app.shutil, "which", return_value="codex.CMD"), \
                patch.object(app, "run_command", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "网络、代理或 HTTPS 证书"):
                app.Handler.generate_proposal(None, {"direction": "自主策划休闲小游戏"})
        runtime = app.runtime_payload()
        self.assertEqual(runtime["mainAgent"]["state"], "failed")
        self.assertIn("证书", runtime["mainAgent"]["message"])

    def test_proposal_returns_full_markdown_instead_of_file_link(self):
        data = Path(self.temp.name) / "proposal-data"
        brief = "# 桌面归位计划\n\n## 核心循环\n\n" + ("拖动物品到正确位置。\n" * 60)

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            if Path(args[0]).name.lower().startswith("codex"):
                app.write_json(Path(folder) / "result.json", {"brief": brief})

        with patch.object(app, "DATA", data), patch.object(app.shutil, "which", return_value="codex.CMD"), \
                patch.object(app, "run_command", side_effect=fake_run):
            result = app.Handler.generate_proposal(None, {"direction": "收纳游戏"})
        self.assertEqual(result["brief"], brief.strip())
        saved = next((data / "proposals").glob("*/PRD.md")).read_text(encoding="utf-8")
        self.assertEqual(saved, brief.strip())
        self.assertEqual(app.runtime_payload()["mainAgent"]["state"], "completed")

    def test_previous_validation_cache_is_not_copied_to_new_build(self):
        ignored = app.PROJECT_COPY_IGNORE("unused", [
            "assets", "validation", ".creator", "cocos-build.log", "validation-ready.png",
        ])
        self.assertNotIn("assets", ignored)
        self.assertIn("validation", ignored)
        self.assertIn(".creator", ignored)
        self.assertIn("cocos-build.log", ignored)
        self.assertIn("validation-ready.png", ignored)

    def test_locked_browser_cache_has_actionable_failure_message(self):
        error = PermissionError("validation/chrome-profile/Default/Cache/LOCK Permission denied")
        note = app.public_failure_note("develop", error)
        self.assertIn("浏览器缓存占用", note)
        self.assertIn("重新安排开发", note)

    def test_blocked_task_is_never_reported_as_running(self):
        row = {**self.row, "status": "blocked", "note": "开发 Agent 执行超时。"}
        history = [
            {"time": 100, "status": "develop", "note": "开发中"},
            {"time": 200, "status": "blocked", "note": row["note"]},
        ]
        task = app.active_task_payload(row, history, {"run": {"status": "running"}})
        self.assertEqual(task["state"], "failed")
        self.assertEqual(task["stateLabel"], "任务已停止，等待处理")
        self.assertFalse(task["isRunning"])

    def test_old_running_attempt_is_marked_superseded(self):
        old = {**self.row, "attempt": 1}
        app.record_run(old, "develop", "working", "running")
        current = {**self.row, "attempt": 2, "status": "queued"}
        summary = app.attempt_summary(current, 1)
        self.assertEqual(summary["displayStatus"], "superseded")
        self.assertIn("后续版本", summary["displayLabel"])

    def test_ui_versions_advance_without_overwriting_history(self):
        root = Path(self.row["root"])
        self.assertEqual(app.approved_ui_version(self.row), "v0.1")
        self.assertEqual(app.next_ui_version(root), "v0.2")
        (root / "02_ui/v0.2/screens").mkdir(parents=True)
        self.assertEqual(app.next_ui_version(root), "v0.3")

    def test_prd_revision_creates_version_and_returns_workflow_to_ui(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "ui_reference_review",
                "waiting", 1, "old feedback", 0, str(root),
            ))
            revised = "# Revised game\n\nOnly three categories are used, one at a time."
            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "revise_prd",
                "brief": revised, "feedback": "Change four categories to three",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "level_queued")
        self.assertEqual(updated["brief"], revised)
        self.assertEqual(app.current_prd_version(updated), "v0.2")
        self.assertTrue((root / "01_product/prd/v0.1/PRD.md").is_file())
        self.assertEqual((root / "01_product/prd/v0.2/PRD.md").read_text(encoding="utf-8"), revised)
        approval = app.read_json(root / "01_product/prd/v0.2/approval.json")
        self.assertEqual(approval["change_summary"], "Change four categories to three")
        self.assertFalse((root / "10_runs/ui/v0.2/inputs/request.json").exists())
        manifest = app.save_input_manifest(updated)
        self.assertEqual(manifest["prd_version"], "v0.2")
        self.assertTrue(any(item["path"] == "01_product/prd/v0.2/PRD.md" for item in manifest["files"]))

    def test_product_chat_generates_and_selects_a_new_prd_version(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "ui_reference_review",
                "waiting", 1, "", 0, str(root),
            ))

        revised = "# Test game\n\nUse eight slots. Unlock the last three gradually."
        handler = object.__new__(app.Handler)
        with patch.object(app, "generate_prd_revision", return_value=revised) as generate:
            result = handler.record_product_chat({
                "id": self.row["id"], "attempt": "1", "scope": "product",
                "version": "v0.1", "target": "prd",
                "message": "Change five slots to eight and unlock the last three gradually.",
                "reference": "",
            })

        with app.connect() as db:
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(result["prdVersion"], "v0.2")
        self.assertEqual(updated["status"], "level_queued")
        self.assertEqual(updated["brief"], revised)
        self.assertEqual(generate.call_args.args[1], "v0.1")
        records = app.conversations(updated)
        self.assertEqual([item["role"] for item in records[-2:]], ["user", "agent"])
        self.assertEqual([item["version"] for item in records[-2:]], ["v0.2", "v0.2"])
        self.assertEqual(records[-1]["status"], "revision_created")
        self.assertIn("v0.2", records[-1]["message"])

    def test_new_project_starts_empty_and_product_chat_creates_draft_prd(self):
        root_parent = Path(self.temp.name) / "new-projects"
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            with patch.object(app, "environment_report", return_value={"ok": True, "checks": []}):
                app.Handler.create_job(None, db, {
                    "title": "空白玩法项目", "engine": "cocos-creator",
                    "device": "mobile", "orientation": "portrait",
                    "root": str(root_parent), "project": str(Path(self.temp.name) / "template"),
                    "cocos": str(Path(self.temp.name) / "CocosCreator.exe"),
                })
            row = db.execute("SELECT * FROM jobs").fetchone()

        project_root = Path(row["root"])
        self.assertEqual(row["status"], "product_draft")
        self.assertEqual(row["brief"], "")
        self.assertIsNone(app.latest_prd_version(row))
        self.assertFalse(any((project_root / "01_product/prd").glob("v*.*")))
        profile = app.read_json(project_root / "project-profile.json")
        self.assertEqual((profile["device"], profile["orientation"]), ("mobile", "portrait"))

        brief = "# 空白玩法项目\n\n## 核心循环\n\n点击并整理物品完成关卡。"
        handler = object.__new__(app.Handler)
        with patch.object(app.Handler, "generate_proposal", return_value={"brief": brief}) as generate:
            result = handler.record_product_chat({
                "id": row["id"], "attempt": "1", "scope": "product",
                "version": "draft", "target": "prd", "message": "做一个整理小游戏",
                "reference": "",
            })
        self.assertIn("运行设备为 手机", generate.call_args.args[0]["direction"])
        self.assertIn("屏幕方向为 竖屏", generate.call_args.args[0]["direction"])

        with app.connect() as db:
            drafted = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
        self.assertEqual(result["prdVersion"], "v0.1")
        self.assertEqual(drafted["status"], "product_review")
        self.assertEqual(app.latest_prd_version(drafted), "v0.1")
        self.assertIsNone(app.current_prd_version(drafted))
        self.assertEqual(app.read_json(project_root / "01_product/prd/v0.1/approval.json")["status"], "draft")

        with app.connect() as db:
            app.Handler.apply_action(None, db, {
                "id": row["id"], "attempt": "1", "action": "confirm_prd",
            })
            confirmed = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
        self.assertEqual(confirmed["status"], "level_queued")
        self.assertEqual(app.current_prd_version(confirmed), "v0.1")
        self.assertFalse((project_root / "10_runs/ui/v0.1/inputs/request.json").exists())

    def test_external_prd_is_imported_as_draft_without_starting_ui(self):
        root = Path(self.row["root"])
        imported = Path(self.temp.name) / "external-prd.md"
        imported.write_text("# 外部游戏 PRD\n\n## 玩法\n\n点击配对。", encoding="utf-8")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "", str(root / "template"), str(root / "CocosCreator.exe"),
                "", "product_draft", "waiting", 1, "", 0, str(root),
            ))
            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "import_prd", "path": str(imported),
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "product_review")
        self.assertEqual(app.latest_prd_version(updated), "v0.2")
        self.assertEqual(app.current_prd_version(updated), "v0.1")
        self.assertEqual(app.read_json(root / "01_product/prd/v0.2/approval.json")["status"], "draft")
        self.assertTrue((root / "01_product/imports/v0.2-external-prd.md").is_file())

    def test_external_prd_reports_title_and_character_limit_separately(self):
        root = Path(self.row["root"])
        missing_title = Path(self.temp.name) / "missing-title.md"
        missing_title.write_text("## 玩法\n\n点击配对。", encoding="utf-8")
        too_long = Path(self.temp.name) / "too-long.md"
        too_long.write_text("# 超长 PRD\n\n" + "游" * app.PRD_MAX_CHARS, encoding="utf-8")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "", str(root / "template"), str(root / "CocosCreator.exe"),
                "", "product_draft", "waiting", 1, "", 0, str(root),
            ))
            with self.assertRaisesRegex(ValueError, "缺少 Markdown 一级标题"):
                app.Handler.apply_action(None, db, {
                    "id": self.row["id"], "attempt": "1", "action": "import_prd",
                    "path": str(missing_title),
                })
            with self.assertRaisesRegex(ValueError, "超过 36000 字符限制"):
                app.Handler.apply_action(None, db, {
                    "id": self.row["id"], "attempt": "1", "action": "import_prd",
                    "path": str(too_long),
                })
        self.assertFalse((root / "01_product/imports/v0.2-missing-title.md").exists())
        self.assertFalse((root / "01_product/imports/v0.2-too-long.md").exists())

    def test_external_ui_page_creates_version_and_preserves_other_screens(self):
        root = Path(self.row["root"])
        screens = root / "02_ui/v0.1/screens"

        def png_header(marker, width=430, height=850):
            return (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"
                    + struct.pack(">II", width, height) + marker)

        for index, name in enumerate(app.UI_SCREEN_TARGETS):
            (screens / f"{name}.png").write_bytes(png_header(bytes([index])))
        imported = Path(self.temp.name) / "external-level-select.png"
        imported.write_bytes(png_header(b"external", 897, 1753))
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test", str(root / "template"), str(root / "CocosCreator.exe"),
                str(screens / "gameplay.png"), "ui_review", "waiting", 1, "", 0, str(root),
            ))
            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "set_ui",
                "target": "level-select", "design": str(imported),
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        new_ui = root / "02_ui/v0.2"
        self.assertEqual(updated["status"], "ui_review")
        self.assertEqual(Path(updated["design"]), new_ui / "screens/gameplay.png")
        self.assertEqual((new_ui / "screens/level-select.png").read_bytes(), imported.read_bytes())
        self.assertEqual((new_ui / "screens/start.png").read_bytes(), (screens / "start.png").read_bytes())
        self.assertEqual((screens / "level-select.png").read_bytes(), png_header(b"\x01"))
        self.assertFalse((new_ui / "approval.json").exists())
        import_record = app.read_json(new_ui / "external-import.json")
        self.assertEqual(import_record["screen"], "level-select")
        self.assertEqual(import_record["sourceSize"], {"width": 897, "height": 1753})

    def test_candidate_ui_is_not_an_approved_development_input(self):
        root = Path(self.row["root"])
        preview = root / "02_ui/v0.2/screens/ui-preview.png"
        preview.parent.mkdir(parents=True)
        preview.write_bytes(b"candidate")
        candidate = {**self.row, "design": str(preview)}
        self.assertEqual(app.current_ui_version(candidate), "v0.2")
        self.assertIsNone(app.approved_ui_version(candidate))
        app.write_json(root / "02_ui/v0.2/approval.json", {"status": "approved"})
        self.assertEqual(app.approved_ui_version(candidate), "v0.2")

    def test_recover_completed_ui_reference_without_redrawing_or_approving(self):
        root = Path(self.row["root"])
        (root / "02_ui/v0.2").mkdir()
        run = app.ui_run_path(self.row, "v0.2")
        workspace = run / "reference-workspace"
        workspace.mkdir(parents=True)
        (workspace / "PRD.md").write_text(self.row["brief"], encoding="utf-8")
        (workspace / "reference-brief.md").write_text("design notes", encoding="utf-8")
        Image.effect_noise((430, 850), 30).save(workspace / "ui-reference.png")
        app.create_assignment(run / "reference-assignment.json", f"{self.row['id']}:ui-reference:v0.2",
                              "UI", [], [], [])
        app.write_json(workspace / "ui-change-plan.json", {"mode": "incremental", "baseUiVersion": "v0.1"})
        app.write_json(workspace / "result.json", {"summary": "finished before restart"})
        with app.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT, title TEXT, brief TEXT, project TEXT, cocos TEXT, "
                       "design TEXT, status TEXT, note TEXT, attempt INTEGER, feedback TEXT, "
                       "auto_retries INTEGER, root TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs WHERE id=?", (self.row["id"],))
            db.execute("DELETE FROM events WHERE job=?", (self.row["id"],))
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], self.row["title"], self.row["brief"], "", "", self.row["design"],
                "blocked", "", 6, "", 0, str(root),
            ))
            db.execute("INSERT INTO events VALUES (?,?,?,?)", (self.row["id"], 0, "ui_design", ""))
            with patch.object(app, "run_command") as cli:
                app.Handler.apply_action(None, db, {"id": self.row["id"], "attempt": "6", "action": "resume_ui_reference"})
                cli.assert_not_called()
            row = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(row["status"], "ui_reference_review")
        self.assertEqual(app.current_ui_version(row), "v0.2")
        self.assertIsNone(app.approved_ui_version(row))
        self.assertTrue((root / "02_ui/v0.2/reference-main-review.json").is_file())

    def test_resume_ui_pages_reuses_generated_screens_and_only_finishes_assets(self):
        root = Path(self.row["root"])
        run = app.ui_run_path(self.row, "v0.1")
        workspace = run / "pages-workspace"
        generated = workspace / "screens"
        generated.mkdir(parents=True)
        original_bytes = {}
        for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"):
            original_bytes[name] = ("existing-" + name).encode("utf-8")
            (generated / name).write_bytes(original_bytes[name])
        app.write_json(run / "failure.json", {"stage": "ui_pages_design", "type": "TimeoutExpired"})

        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "blocked",
                "timed out", 1, "", 0, str(root),
            ))
            blocked = db.execute("SELECT * FROM jobs").fetchone()
            self.assertTrue(app.resumable_ui_pages(blocked))
            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "resume_ui_pages",
            })
            queued = db.execute("SELECT * FROM jobs").fetchone()

        self.assertEqual(queued["status"], "ui_pages_queued")
        self.assertTrue((run / "resume.json").is_file())
        prompts = []

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            if Path(args[0]).name.lower().startswith("codex"):
                prompts.append(prompt.decode("utf-8"))
                folder = Path(folder)
                (folder / "page-map.md").write_text("map", encoding="utf-8")
                (folder / "asset-plan.md").write_text("plan", encoding="utf-8")
                write_required_assets(folder / "required-assets.json", "bin.png")
                (folder / "handoff.md").write_text("handoff", encoding="utf-8")
                (folder / "assets").mkdir(exist_ok=True)
                (folder / "assets/bin.png").write_bytes(b"asset")
                app.write_json(folder / ".studio-result.json", {"summary": "resumed"})

        with patch.object(app, "run_command", side_effect=fake_run), \
                patch.object(app, "review_ui_page_semantics", side_effect=approve_ui_page_semantics), \
                patch.object(app.shutil, "which", return_value="codex.CMD"):
            app.produce_ui_pages(queued)

        self.assertIn("禁止重新调用 imagegen", prompts[0])
        self.assertIn("游戏首页/主菜单", prompts[0])
        for name, content in original_bytes.items():
            self.assertEqual((generated / name).read_bytes(), content)
        self.assertFalse((run / "resume.json").exists())
        with app.connect() as db:
            completed = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(completed["status"], "ui_review")

    def test_semantically_invalid_ui_pages_cannot_resume_as_completed(self):
        run = app.ui_run_path(self.row, "v0.1")
        screens = run / "pages-workspace/screens"
        screens.mkdir(parents=True)
        for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"):
            (screens / name).write_bytes(b"image")
        app.write_json(run / "failure.json", {"stage": "ui_pages_design"})
        app.write_json(run / "ui-page-review.json", {
            "passed": False, "homeIsMenu": False, "levelSelectIsUsable": True,
            "gameplayIsPlayable": True,
            "resultPagesAreDistinct": True, "visualLanguageConsistent": True,
            "summary": "start is gameplay", "defects": ["首页被局内页面替代"],
        })
        blocked = {**self.row, "status": "blocked"}

        self.assertFalse(app.resumable_ui_pages(blocked))

    def test_ui_agent_pipeline_requires_and_copies_deliverables(self):
        root = Path(self.row["root"])
        user_reference = root / "user-reference.png"
        user_reference.write_bytes(b"user reference")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"), str(root / "CocosCreator.exe"),
                "", "ui_queued", "queued", 1, "strong visual hierarchy", 0, str(root),
            ))
            db.commit()
            row = db.execute("SELECT * FROM jobs").fetchone()
        app.stage_ui_reference(row, str(user_reference), "v0.2")
        app.save_ui_task_request(row, "v0.2", "use the tall open bin from the latest reference", "element")
        codex_calls = []
        codex_prompts = []

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            if Path(args[0]).name.lower().startswith("codex"):
                codex_calls.append(args)
                codex_prompts.append(prompt.decode("utf-8"))
                folder = Path(folder)
                if folder.name == "reference-workspace":
                    Image.effect_noise((430, 850), 30).save(folder / "ui-reference.png")
                    (folder / "reference-brief.md").write_text("map, scene and HUD rules", encoding="utf-8")
                    app.write_json(folder / "ui-change-plan.json", {
                        "schema": 1, "baseUiVersion": None, "mode": "initial",
                        "reusedScreens": [], "modifiedScreens": [], "addedScreens": ["gameplay"],
                        "reusedComponents": [], "modifiedComponents": [], "addedComponents": ["board"],
                        "requiredAssetChanges": [], "reason": "first UI",
                    })
                elif folder.name == "pages-workspace":
                    screens = folder / "screens"
                    screens.mkdir()
                    for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"):
                        (screens / name).write_bytes(name.encode("utf-8"))
                    (folder / "page-map.md").write_text("page and scene map", encoding="utf-8")
                    (folder / "asset-plan.md").write_text("plan", encoding="utf-8")
                    write_required_assets(folder / "required-assets.json", "button.png")
                    (folder / "handoff.md").write_text("handoff", encoding="utf-8")
                    (folder / "assets").mkdir()
                    (folder / "assets/button.png").write_bytes(b"asset")
                    app.write_json(folder / ".studio-result.json", {"summary": "generated"})

        with patch.object(app, "run_command", side_effect=fake_run), patch.object(app.shutil, "which", return_value="codex.CMD"):
            app.produce_ui(row)

        with app.connect() as db:
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(updated["status"], "ui_reference_review")
        self.assertTrue(any(str(value).endswith("user-reference.png") for value in codex_calls[0]))
        self.assertGreaterEqual(codex_calls[0].count("-i"), 1)
        self.assertIn("use the tall open bin from the latest reference", codex_prompts[0])
        self.assertNotIn("strong visual hierarchy", codex_prompts[0])
        self.assertIn(app.UI_REFERENCE_MODES["element"], codex_prompts[0])
        self.assertTrue((root / "02_ui/v0.2/screens/ui-reference.png").is_file())
        self.assertTrue((root / "02_ui/v0.2/reference-brief.md").is_file())
        self.assertTrue((root / "02_ui/v0.2/ui-change-plan.json").is_file())
        self.assertTrue((root / "02_ui/v0.2/reference-assignment.json").is_file())
        reference_review = app.read_json(root / "02_ui/v0.2/reference-main-review.json")
        self.assertEqual(reference_review["reviewer"], "主 Agent")
        self.assertEqual(reference_review["result"], "通过")

        with app.connect() as db:
            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "approve_ui_reference",
            })
            pages_row = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(pages_row["status"], "ui_pages_queued")

        with patch.object(app, "run_command", side_effect=fake_run), \
                patch.object(app, "review_ui_page_semantics", side_effect=approve_ui_page_semantics), \
                patch.object(app.shutil, "which", return_value="codex.CMD"):
            app.produce_ui_pages(pages_row)

        with app.connect() as db:
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(updated["status"], "ui_review")
        for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"):
            self.assertTrue((root / "02_ui/v0.2/screens" / name).is_file())
        self.assertTrue((root / "02_ui/v0.2/assets/button.png").is_file())
        self.assertTrue((root / "02_ui/v0.2/page-map.md").is_file())
        self.assertTrue((root / "02_ui/v0.2/asset-plan.md").is_file())
        self.assertTrue((root / "02_ui/v0.2/pages-assignment.json").is_file())
        self.assertTrue((root / "02_ui/v0.2/ui-page-review.json").is_file())
        ui_review = app.read_json(root / "02_ui/v0.2/main-review.json")
        self.assertEqual(ui_review["reviewer"], "主 Agent")
        self.assertEqual(ui_review["result"], "通过")

    def test_art_and_motion_gate_runs_before_development(self):
        root = Path(self.row["root"])
        ui = root / "02_ui/v0.1"
        for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"):
            (ui / "screens" / name).write_bytes(name.encode("utf-8"))
        (ui / "asset-plan.md").write_text("plan", encoding="utf-8")
        write_required_assets(ui / "required-assets.json", "player.png")
        (ui / "handoff.md").write_text("handoff", encoding="utf-8")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"), str(root / "CocosCreator.exe"),
                self.row["design"], "production_queued", "queued", 1, "", 0, str(root),
            ))
            db.commit()
            row = db.execute("SELECT * FROM jobs").fetchone()

        def fake_run(args, folder, log, timeout, valid=(0,), prompt=None):
            folder = Path(folder)
            if folder.name == "contract-review-output":
                manifest = app.read_json(folder.parent / "input/required-assets.json")
                for asset in manifest["assets"]:
                    asset["renderMode"] = "sprite"
                    asset["nineSlice"] = None
                app.write_json(folder / "required-assets.json", manifest)
                app.write_json(folder / "nine-slice-analysis.json", {
                    "schema": 1,
                    "reviewedPages": [
                        "start.png", "level-select.png", "gameplay.png",
                        "result-win.png", "result-lose.png",
                    ],
                    "decisions": [],
                })
            if folder.name == "art-output":
                app.write_json(folder / "art-requirements.json", {"required": True, "reason": "missing player"})
                (folder / "art-report.md").write_text("art ready", encoding="utf-8")
                (folder / "assets").mkdir()
                Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(folder / "assets/player.png")
            if folder.name == "asset-qa-output":
                assembly = folder / "assembly"
                assembly.mkdir()
                for name in app.UI_ASSET_QA_PAGES:
                    Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(assembly / name)
                app.write_json(folder / "ui-asset-qa.json", {
                    "schema": 1, "passed": True,
                    "reviewedPages": list(app.UI_ASSET_QA_PAGES),
                    "checkedAssetIds": ["player"],
                    "checks": [{
                        "id": "QA-01", "criterion": "five-page assembly",
                        "passed": True, "evidence": "assembly/start.png",
                    }],
                    "defects": [], "repairTargets": [], "summary": "passed",
                })
            if folder.name == "motion-output":
                app.write_json(folder / "motion-requirements.json", {"required": True, "mode": "tween", "reason": "feedback"})
                (folder / "motion-report.md").write_text("motion ready", encoding="utf-8")
                app.write_json(folder / "motion-reference-selection.json", {
                    "selectedPatterns": [{"id": "input.button.press-soft", "reason": "frequent input", "adaptation": "soft"}],
                    "rejectedPatterns": [], "gameMotionLanguage": "gentle",
                })
                app.write_json(folder / "motion-spec.json", {
                    "animations": ["bounce"], "knowledgeRefs": ["input.button.press-soft"],
                })
            if folder.name == "audio-output":
                app.write_json(folder / "result.json", {"summary": "audio ready"})
                app.write_json(folder / "audio-requirements.json", {"required": True, "reason": "interaction feedback"})
                (folder / "audio-report.md").write_text("audio plan ready", encoding="utf-8")
                app.write_json(folder / "audio-events.json", {"schema": 1, "events": [
                    {"id": "ui_click", "trigger": "click", "baseTrack": "btn_click.mp3",
                     "sourceMaster": "../input/audio-kit/btn_click.mp3",
                     "adaptationReason": "lighter pitch for this casual UI",
                     "transform": {"pitchSemitones": 1, "playbackRate": 1.02, "gainDb": -3,
                                   "trimStartMs": 0, "maxDurationMs": 100, "fadeOutMs": 20},
                     "volume": 0.8, "cooldownMs": 80, "loop": False}
                ]})

        def fake_audio_render(source, target, transform):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            return target

        with patch.object(app, "run_command", side_effect=fake_run) as commands, \
                patch.object(app.shutil, "which", return_value="codex.CMD"), \
                patch.object(app, "configured_game_design_library", return_value=None), \
                patch.object(app, "configured_reference_audio_library", return_value=None), \
                patch.object(app, "render_adjusted_audio_clip", side_effect=fake_audio_render), \
                patch.object(app, "generate_asset_overview", return_value={"assetCount": 1}):
            with patch.object(app, "publish_art_delivery", side_effect=OSError("temporary file lock")):
                with self.assertRaisesRegex(OSError, "temporary file lock"):
                    app.produce_assets(row)
            with patch.object(app, "render_adjusted_audio_clip", side_effect=OSError("audio output locked")):
                with self.assertRaisesRegex(OSError, "audio output locked"):
                    app.produce_assets(row)
            app.write_json(app.production_run_path(row, "v0.1") / "failure.json", {"stage": "audio_design"})
            app.produce_assets(row)
        self.assertEqual(sum(call.args[1].name == "art-output" for call in commands.call_args_list), 1)
        self.assertEqual(sum(call.args[1].name == "motion-output" for call in commands.call_args_list), 1)
        self.assertEqual(sum(call.args[1].name == "audio-output" for call in commands.call_args_list), 1)

        with app.connect() as db:
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(updated["status"], "production_review")
        self.assertTrue((root / "03_assets/v0.1/production/player.png").is_file())
        self.assertTrue((root / "04_motion/v0.1/motion-spec.json").is_file())
        self.assertTrue((root / "04_motion/v0.1/motion-reference-selection.json").is_file())
        self.assertTrue((root / "10_runs/production/v0.1/workspace/input/motion-knowledge/patterns.json").is_file())
        self.assertTrue((root / "05_audio/v0.1/audio-events.json").is_file())
        audio_events = app.read_json(root / "05_audio/v0.1/audio-events.json")
        self.assertFalse(audio_events["events"][0]["generatedPreview"])
        self.assertTrue(audio_events["events"][0]["renderedFromDefaultKit"])
        self.assertEqual(audio_events["events"][0]["license"], "CC0-1.0")
        self.assertTrue((root / "05_audio/v0.1" / audio_events["events"][0]["source"]).is_file())
        summary = app.read_json(root / "10_runs/production/v0.1/production-summary.json")
        self.assertEqual(summary["motion"]["mode"], "tween")
        run = root / "10_runs/production/v0.1"
        for name in ("art-assignment.json", "ui-asset-qa-assignment.json", "art-main-review.json", "motion-assignment.json", "motion-main-review.json", "audio-assignment.json", "audio-main-review.json"):
            self.assertTrue((run / name).is_file(), name)
        self.assertTrue((root / "03_assets/v0.1/qa/ui-asset-qa.json").is_file())
        self.assertEqual(app.read_json(run / "motion-main-review.json")["reviewer"], "主 Agent")

    def test_ui_asset_qa_blocks_major_defects_and_requires_repair_targets(self):
        output = Path(self.temp.name) / "asset-qa-output"
        assembly = output / "assembly"
        assembly.mkdir(parents=True)
        for name in app.UI_ASSET_QA_PAGES:
            Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(assembly / name)
        manifest = {"schema": 1, "assets": [{
            "id": "hero_cat", "filename": "hero_cat.png", "delivery": "file",
            "required": True,
        }]}
        report = {
            "schema": 1, "passed": True,
            "reviewedPages": list(app.UI_ASSET_QA_PAGES),
            "checkedAssetIds": ["hero_cat"],
            "checks": [{"id": "QA-01", "criterion": "shape", "passed": False,
                        "evidence": "assembly/start.png"}],
            "defects": [{
                "id": "QA-01", "severity": "major", "page": "start.png",
                "expected": "approved cat", "actual": "different cat",
                "evidence": "assembly/start.png", "assetIds": ["hero_cat"],
            }],
            "repairTargets": [], "summary": "cat does not match",
        }

        errors = app.ui_asset_qa_errors(report, output, manifest)

        self.assertTrue(any("repairTargets" in error for error in errors))
        self.assertTrue(any("错误标记为通过" in error for error in errors))

        minor_report = {
            **report,
            "passed": False,
            "defects": [{
                **report["defects"][0],
                "severity": "minor",
            }],
            "repairTargets": [{
                "assetId": "hero_cat",
                "filename": "hero_cat.png",
                "reason": "minor polish",
            }],
        }
        minor_errors = app.ui_asset_qa_errors(minor_report, output, manifest)
        self.assertTrue(any("minor" in error for error in minor_errors))
        self.assertTrue(any("blocking/major" in error for error in minor_errors))

    def test_ui_asset_qa_allows_minor_defects_for_existing_optional_assets(self):
        workspace = Path(self.temp.name)
        output = workspace / "asset-qa-output"
        assembly = output / "assembly"
        qa_art = workspace / "input" / "qa-art"
        assembly.mkdir(parents=True)
        qa_art.mkdir(parents=True)
        for name in app.UI_ASSET_QA_PAGES:
            Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(assembly / name)
        Image.new("RGBA", (4, 4), (40, 50, 60, 255)).save(qa_art / "optional_glow.png")
        manifest = {"schema": 1, "assets": [{
            "id": "hero_cat", "filename": "hero_cat.png", "delivery": "file",
            "required": True,
        }]}
        report = {
            "schema": 1, "passed": True,
            "reviewedPages": list(app.UI_ASSET_QA_PAGES),
            "checkedAssetIds": ["hero_cat"],
            "checks": [{"id": "QA-01", "criterion": "shape", "passed": True,
                        "evidence": "assembly/start.png"}],
            "defects": [{
                "id": "QA-02", "severity": "minor", "page": "start.png",
                "expected": "slightly softer glow", "actual": "glow is a little strong",
                "evidence": "assembly/start.png", "assetIds": ["optional_glow"],
            }],
            "repairTargets": [], "summary": "passed with optional polish",
        }

        self.assertEqual(app.ui_asset_qa_errors(report, output, manifest), [])
        app.write_json(output / "ui-asset-qa.json", report)
        self.assertIsNotNone(app.reusable_ui_asset_qa_report(output, manifest, [qa_art]))

        report_mtime = (output / "ui-asset-qa.json").stat().st_mtime
        os.utime(qa_art / "optional_glow.png", (report_mtime + 2, report_mtime + 2))
        self.assertIsNone(app.reusable_ui_asset_qa_report(output, manifest, [qa_art]))

        report["defects"][0]["assetIds"] = ["missing_optional_glow"]
        errors = app.ui_asset_qa_errors(report, output, manifest)
        self.assertTrue(any("不存在的可选素材" in error for error in errors))

    def test_missing_audio_sources_receive_listenable_original_previews(self):
        output = Path(self.temp.name) / "audio-output"
        output.mkdir()
        events = {"schema": 1, "events": [
            {"id": "ui_click", "source": "missing", "volume": 0.8, "cooldownMs": 80, "loop": False},
            {"id": "level_success", "source": "missing", "volume": 0.9, "cooldownMs": 200, "loop": False},
        ]}

        updated = app.ensure_audio_previews(output, events)

        for event in updated["events"]:
            clip = output / event["source"]
            self.assertTrue(clip.is_file())
            self.assertEqual(event["license"], "procedural-original")
            self.assertGreater(app.audio_clip_duration(clip), 0.1)

    def test_qa_recording_requires_real_45_second_media(self):
        clip = Path(self.temp.name) / "preview.webm"
        clip.write_bytes(b"webm")
        completed = subprocess.CompletedProcess([], 0, stdout="45.125\n", stderr="")

        with patch.object(app.shutil, "which", return_value="ffprobe"), \
                patch.object(app.subprocess, "run", return_value=completed) as run:
            duration = app.video_duration_seconds(clip)

        self.assertEqual(app.QA_RECORDING_SECONDS, 45)
        self.assertEqual(duration, 45.125)
        self.assertIn(str(clip), run.call_args.args[0])

    def test_asset_overview_is_generated_outside_runtime_assets(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        png = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"
               + (16).to_bytes(4, "big") + (16).to_bytes(4, "big") + b"\x08\x06\x00\x00\x00")
        (production / "item_apple.png").write_bytes(png)
        (production / "ui_button.png").write_bytes(png)

        class FakePage:
            def set_content(self, document, wait_until=None):
                self.document = document

            def screenshot(self, path, full_page=False):
                Path(path).write_bytes(b"overview-image")

        class FakeBrowser:
            def new_page(self, **kwargs):
                return FakePage()

            def close(self):
                pass

        class FakeChromium:
            def launch(self):
                return FakeBrowser()

        class FakePlaywright:
            chromium = FakeChromium()

        class FakeContext:
            def __enter__(self):
                return FakePlaywright()

            def __exit__(self, *args):
                pass

        with patch("playwright.sync_api.sync_playwright", return_value=FakeContext()):
            result = app.generate_asset_overview(self.row, "v0.1")

        showcase = root / "03_assets/v0.1/showcase"
        self.assertEqual(result["assetCount"], 2)
        self.assertTrue((showcase / "asset-overview.png").is_file())
        self.assertEqual(app.read_json(showcase / "asset-overview.json")["width"], 1600)
        self.assertFalse((production / "asset-overview.png").exists())

    def test_nine_slice_preview_is_generated_from_approved_contract(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        source = Image.new("RGBA", (80, 48), (240, 174, 72, 255))
        source.save(production / "ui_button_primary.png")
        app.write_json(production / "required-assets.json", {
            "schema": 1,
            "assets": [{
                "id": "ui_button_primary", "filename": "ui_button_primary.png",
                "delivery": "file", "required": True,
                "renderMode": "nine-slice",
                "nineSlice": {"left": 16, "right": 16, "top": 12, "bottom": 12},
            }],
        })

        result = app.generate_nine_slice_preview(self.row, "v0.1")

        preview = root / "03_assets/v0.1/showcase/nine-slice-preview.png"
        self.assertTrue(preview.is_file())
        self.assertEqual(result["assetCount"], 1)
        self.assertGreater(result["assets"][0]["wideSize"][0], 80)
        self.assertGreater(result["assets"][0]["tallSize"][1], 48)
        with Image.open(preview) as rendered:
            self.assertGreater(rendered.width, 1000)
            self.assertGreater(rendered.height, 300)

    def test_required_asset_contract_expands_and_blocks_missing_variants(self):
        assets = []
        for suit in ("wan", "dot", "bamboo"):
            for number in range(1, 10):
                asset_id = f"tile_{suit}_{number}"
                assets.append({
                    "id": asset_id,
                    "filename": asset_id + ".png",
                    "delivery": "file",
                    "source": "prd",
                    "required": True,
                })
        manifest = {"schema": 1, "assets": assets}
        self.assertEqual(app.required_asset_manifest_errors(manifest), [])
        self.assertEqual(len(app.required_asset_files(manifest)), 27)

        production = Path(self.row["root"]) / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        for filename in app.required_asset_files(manifest)[:-1]:
            (production / filename).write_bytes(b"png")
        self.assertEqual(app.missing_required_assets(manifest, production), ["tile_bamboo_9.png"])

        failed = app.failed_required_asset_files(
            manifest,
            ["tile_wan_1.png: expected 128x128, got 120x128"],
            ["tile_bamboo_8.png: sprite contains a detached visible fragment"],
            ["tile_wan_2.png 尺寸为 100x73，合同要求 59x64"],
            ["tile_wan_3.png size is 92x54; contract requires 43x48"],
        )
        self.assertEqual(
            failed,
            {"tile_wan_1.png", "tile_wan_2.png", "tile_wan_3.png", "tile_bamboo_8.png"},
        )

        compressed = {"schema": 1, "assets": [{
            "id": "tile_wan_1..9", "filename": "tile_wan_1..9.png",
            "delivery": "file", "source": "prd", "required": True,
        }]}
        self.assertTrue(app.required_asset_manifest_errors(compressed))

    def test_required_asset_contract_rejects_wrong_png_dimensions(self):
        production = Path(self.row["root"]) / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        asset = production / "tile_orange.png"

        def png_header(width, height):
            return (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"
                    + width.to_bytes(4, "big") + height.to_bytes(4, "big"))

        manifest = {"schema": 1, "assets": [{
            "id": "tile_orange", "filename": "tile_orange.png",
            "delivery": "file", "source": "both", "required": True,
            "notes": "橙子；256x256透明PNG",
        }]}
        asset.write_bytes(png_header(128, 128))
        self.assertEqual(
            app.required_asset_file_errors(manifest, production),
            ["tile_orange.png 尺寸为 128x128，合同要求 256x256"],
        )
        asset.write_bytes(png_header(256, 256))
        self.assertEqual(app.required_asset_file_errors(manifest, production), [])

        manifest["assets"][0]["notes"] = (
            "无字按钮底。 九宫格审查：页面显示约 303×89、264×76，中央可拉伸。"
        )
        asset.write_bytes(png_header(269, 131))
        self.assertEqual(app.required_asset_file_errors(manifest, production), [])

        manifest["assets"][0]["notes"] = (
            "source page 430x850; extracted composite card 140x140"
        )
        asset.write_bytes(png_header(140, 140))
        self.assertEqual(app.required_asset_file_errors(manifest, production), [])

        manifest["assets"][0].update({
            "dimensions": [140, 140],
            "notes": "source page 430x850; extracted composite card 140x140",
        })
        asset.write_bytes(png_header(140, 140))
        self.assertEqual(app.required_asset_manifest_errors(manifest), [])
        self.assertEqual(app.required_asset_file_errors(manifest, production), [])

        manifest["assets"][0]["dimensions"] = [140]
        self.assertTrue(any(
            "dimensions must be" in error
            for error in app.required_asset_manifest_errors(manifest)
        ))

    def test_art_delivery_resolves_ambiguous_source_dimensions_only(self):
        folder = Path(self.temp.name)
        asset = {
            "id": "ui_button", "filename": "ui_button.png", "delivery": "file",
            "source": "ui", "required": True, "notes": "256x73 and 205x44",
            "renderMode": "nine-slice", "nineSlice": {"left": 12, "right": 12, "top": 8, "bottom": 8},
        }
        manifest = {"schema": 1, "assets": [asset]}
        Image.new("RGBA", (256, 74)).save(folder / asset["filename"])
        delivery = {"assets": [{**asset, "dimensions": [256, 73], "renderMode": "sprite"}]}
        self.assertTrue(app.required_asset_file_errors(
            app.apply_art_source_dimensions(manifest, delivery, folder), folder,
        ))
        delivery["assets"][0]["dimensions"] = [256, 74]
        resolved = app.apply_art_source_dimensions(manifest, delivery, folder)
        self.assertEqual(resolved["assets"], [{**asset, "dimensions": [256, 74]}])
        self.assertEqual(app.required_asset_file_errors(resolved, folder), [])
        self.assertNotIn("dimensions", asset)
        asset["dimensions"] = [256, 73]
        self.assertTrue(app.required_asset_file_errors(
            app.apply_art_source_dimensions(manifest, delivery, folder), folder,
        ))

    def test_art_delivery_rejects_invalid_candidate_before_overwriting_current_assets(self):
        root = Path(self.temp.name)
        production = root / "production"
        output = root / "art-output"
        assets = output / "assets"
        production.mkdir()
        assets.mkdir(parents=True)
        existing = production / "player.png"
        Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(existing)
        before = existing.read_bytes()
        manifest = {"schema": 1, "assets": [{
            "id": "player", "filename": "player.png", "delivery": "file",
            "source": "both", "required": True, "dimensions": [16, 16],
            "renderMode": "sprite", "nineSlice": None,
        }]}
        app.write_json(production / "required-assets.json", manifest)
        analysis = root / "nine-slice-analysis.json"
        app.write_json(analysis, {
            "schema": 1, "decisions": [], "reviewedPages": [
                "start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png",
            ],
        })
        candidate = assets / "player.png"
        for invalid in (b"bad PNG", None):
            if invalid is None:
                Image.new("RGBA", (12, 16)).save(candidate)
            else:
                candidate.write_bytes(invalid)
            with self.assertRaises(app.ArtDeliveryValidationError):
                app.publish_art_delivery(production, output, manifest, analysis, preliminary_manifest=manifest)
            self.assertEqual(existing.read_bytes(), before)
            self.assertEqual(app.read_json(production / "required-assets.json"), manifest)
        Image.new("RGBA", (16, 16), (40, 50, 60, 255)).save(candidate)
        self.assertEqual(app.publish_art_delivery(
            production, output, manifest, analysis, preliminary_manifest=manifest,
        ), manifest)
        self.assertEqual(existing.read_bytes(), candidate.read_bytes())

        reviewed_asset = dict(manifest["assets"][0])
        reviewed_asset.pop("dimensions")
        preliminary = {"schema": 1, "assets": [{**reviewed_asset, "notes": "交付尺寸 16x16"}]}
        reviewed = {"schema": 1, "assets": [{**reviewed_asset, "notes": "16x16 或 24x24"}]}
        app.write_json(output / "required-assets.json", {"assets": [{**reviewed_asset, "dimensions": [24, 24]}]})
        before = existing.read_bytes()
        Image.new("RGBA", (24, 24), (10, 20, 30, 255)).save(candidate)
        with self.assertRaisesRegex(app.ArtDeliveryValidationError, "player 九宫格复核不得修改 dimensions"):
            app.publish_art_delivery(production, output, reviewed, analysis, preliminary_manifest=preliminary)
        self.assertEqual(existing.read_bytes(), before)
        self.assertEqual(app.read_json(production / "required-assets.json"), manifest)

        preliminary["assets"][0].pop("notes")
        resolved = app.publish_art_delivery(production, output, reviewed, analysis, preliminary_manifest=preliminary)
        self.assertEqual(resolved["assets"][0]["dimensions"], [24, 24])
        self.assertEqual(existing.read_bytes(), candidate.read_bytes())
        self.assertEqual(app.render_contract_review_errors(
            preliminary, resolved, app.read_json(analysis), delivery_folder=production,
        ), [])

    def test_ui_surface_contract_requires_nine_slice_insets(self):
        surface = {
            "id": "ui_panel", "filename": "ui_panel.png",
            "delivery": "file", "source": "ui", "required": True,
        }
        errors = app.required_asset_manifest_errors({"schema": 1, "assets": [surface]})
        self.assertTrue(any("renderMode=nine-slice" in error for error in errors))
        self.assertTrue(any("nineSlice insets" in error for error in errors))

        surface.update({
            "renderMode": "nine-slice",
            "nineSlice": {"left": 24, "right": 24, "top": 20, "bottom": 20},
        })
        self.assertEqual(
            app.required_asset_manifest_errors({"schema": 1, "assets": [surface]}),
            [],
        )

    def test_pre_review_contract_does_not_force_toggle_track_to_nine_slice(self):
        toggle = {
            "id": "ui_toggle_track_on", "filename": "ui_toggle_track_on.png",
            "delivery": "file", "source": "prd", "required": True,
            "renderMode": "sprite", "nineSlice": None,
            "notes": "Fixed-size settings toggle track reused by three rows.",
        }
        manifest = {"schema": 1, "assets": [toggle]}
        self.assertTrue(app.required_asset_manifest_errors(manifest))
        self.assertEqual(
            app.required_asset_manifest_errors(manifest, enforce_surface_heuristics=False),
            [],
        )

    def test_nine_slice_prose_cannot_contradict_machine_contract(self):
        modal = {
            "id": "modal_win", "filename": "modal_win.png",
            "delivery": "file", "source": "both", "required": True,
            "notes": "成功无字九宫格面板。",
            "renderMode": "sprite", "nineSlice": None,
        }

        errors = app.required_asset_manifest_errors({"schema": 1, "assets": [modal]})

        self.assertTrue(any("renderMode=nine-slice" in error for error in errors))
        self.assertTrue(any("nineSlice insets" in error for error in errors))

    def test_art_agent_render_contract_review_can_override_name_heuristic_with_evidence(self):
        original = {"schema": 1, "assets": [{
            "id": "ui_story_panel", "filename": "ui_story_panel.png",
            "delivery": "file", "source": "ui", "required": True,
            "dimensions": [320, 180], "renderMode": "nine-slice",
            "nineSlice": {"left": 32, "right": 32, "top": 28, "bottom": 28},
            "notes": "UI 初步判断为面板。",
        }]}
        reviewed = {"schema": 1, "assets": [{
            "id": "ui_story_panel", "filename": "ui_story_panel.png",
            "delivery": "file", "source": "ui", "required": True,
            "dimensions": [320, 180], "renderMode": "sprite", "nineSlice": None,
            "notes": "中央为不可拉伸的方向性庭院插画，固定尺寸使用。",
        }]}
        analysis = {
            "schema": 1,
            "reviewedPages": [
                "start.png", "level-select.png", "gameplay.png",
                "result-win.png", "result-lose.png",
            ],
            "decisions": [{
                "assetId": "ui_story_panel", "usageScreens": ["start.png"],
                "renderMode": "sprite", "stretchAxes": "none",
                "centerStretchSafe": False, "protectedRegions": ["中央插画"],
                "nineSlice": None, "reason": "中央插画不可重复或拉伸。",
            }],
        }

        self.assertEqual(
            app.render_contract_review_errors(original, reviewed, analysis),
            [],
        )

        folder = Path(self.temp.name)
        image = folder / "ui_story_panel.png"
        Image.new("RGBA", (320, 180)).save(image)
        original["assets"][0].pop("dimensions")
        dimension_error = "ui_story_panel 九宫格复核不得修改 dimensions"
        self.assertIn(dimension_error, app.render_contract_review_errors(original, reviewed, analysis))
        self.assertEqual(
            app.render_contract_review_errors(original, reviewed, analysis, delivery_folder=folder),
            [],
        )
        delivery = app.apply_art_source_dimensions(original, reviewed, folder)
        self.assertEqual(delivery["assets"][0]["dimensions"], [320, 180])
        original["assets"][0]["notes"] = "固定交付尺寸 300x180"
        self.assertIn(dimension_error, app.render_contract_review_errors(
            original, reviewed, analysis, delivery_folder=folder,
        ))
        original["assets"][0]["notes"] = "固定尺寸使用。"
        original["assets"][0]["dimensions"] = [300, 180]
        self.assertIn(dimension_error, app.render_contract_review_errors(
            original, reviewed, analysis, delivery_folder=folder,
        ))
        original["assets"][0].pop("dimensions")
        Image.new("RGBA", (320, 181)).save(image)
        self.assertIn(dimension_error, app.render_contract_review_errors(
            original, reviewed, analysis, delivery_folder=folder,
        ))

    def test_art_agent_render_contract_review_requires_all_pages_and_ui_assets(self):
        asset = {
            "id": "ui_button_primary", "filename": "ui_button_primary.png",
            "delivery": "file", "source": "both", "required": True,
            "renderMode": "nine-slice",
            "nineSlice": {"left": 24, "right": 24, "top": 20, "bottom": 20},
        }
        original = {"schema": 1, "assets": [asset]}
        reviewed = {"schema": 1, "assets": [{**asset, "filename": "renamed.png"}]}
        analysis = {"schema": 1, "reviewedPages": ["start.png"], "decisions": []}

        errors = app.render_contract_review_errors(original, reviewed, analysis)

        self.assertTrue(any("不得修改 filename" in error for error in errors))
        self.assertTrue(any("必须查看首页" in error for error in errors))
        self.assertTrue(any("漏掉 UI 素材" in error for error in errors))

    def test_render_contract_review_does_not_require_modes_for_code_assets(self):
        code_asset = {
            "id": "anim_tile_drop", "filename": "", "delivery": "code",
            "source": "prd", "required": True, "notes": "Cocos tween",
        }
        original = {"schema": 1, "assets": [code_asset]}
        reviewed = {"schema": 1, "assets": [dict(code_asset)]}
        analysis = {
            "schema": 1,
            "reviewedPages": [
                "start.png", "level-select.png", "gameplay.png",
                "result-win.png", "result-lose.png",
            ],
            "decisions": [],
        }

        self.assertEqual(
            app.render_contract_review_errors(original, reviewed, analysis),
            [],
        )

    def test_transparent_sprite_validation_rejects_tiny_off_center_crop(self):
        production = Path(self.row["root"]) / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        asset = production / "tile_orange.png"

        def png_chunk(name, payload):
            return (struct.pack(">I", len(payload)) + name + payload
                    + struct.pack(">I", binascii.crc32(name + payload) & 0xffffffff))

        def rgba_png(width, height, box):
            rows = bytearray()
            left, top, right, bottom = box
            for y in range(height):
                rows.append(0)
                for x in range(width):
                    alpha = 255 if left <= x < right and top <= y < bottom else 0
                    rows.extend((255, 128, 0, alpha))
            ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
            return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr)
                    + png_chunk(b"IDAT", zlib.compress(bytes(rows))) + png_chunk(b"IEND", b""))

        manifest = {"schema": 1, "assets": [{
            "id": "tile_orange", "filename": "tile_orange.png",
            "delivery": "file", "source": "both", "required": True,
            "notes": "64x64\u900f\u660ePNG",
        }]}
        asset.write_bytes(rgba_png(64, 64, (2, 2, 10, 10)))
        errors = app.required_asset_visual_errors(manifest, production)
        self.assertTrue(any("too small" in error for error in errors))
        self.assertTrue(any("not centered" in error for error in errors))

        asset.write_bytes(rgba_png(64, 64, (16, 16, 48, 48)))
        self.assertEqual(app.required_asset_visual_errors(manifest, production), [])

        effect = production / "fx_confetti_piece.png"
        effect.write_bytes(rgba_png(64, 64, (25, 24, 39, 40)))
        effect_manifest = {"schema": 1, "assets": [{
            "id": "fx_confetti_piece", "filename": effect.name,
            "delivery": "file", "source": "ui", "required": True,
            "notes": "64x64\u900f\u660ePNG\uff0c\u5355\u7247\u5c0f\u5f69\u7eb8",
        }]}
        self.assertEqual(app.required_asset_visual_errors(effect_manifest, production), [])

        item = production / "item_fruit_apple.png"
        item.write_bytes(rgba_png(64, 64, (18, 2, 50, 40)))
        item_manifest = {"schema": 1, "assets": [{
            "id": "item_fruit_apple", "filename": item.name,
            "delivery": "file", "source": "both", "required": True,
            "notes": "64x64\u900f\u660ePNG\uff0c\u4fdd\u7559\u679c\u6897\u4e0a\u65b9\u8f6e\u5ed3",
        }]}
        self.assertEqual(app.required_asset_visual_errors(item_manifest, production), [])

        composite = production / "result_card_composite.png"
        composite.write_bytes(rgba_png(64, 64, (0, 0, 64, 64)))
        composite_manifest = {"schema": 1, "assets": [{
            "id": "result_card_composite", "filename": composite.name,
            "delivery": "file", "source": "ui", "required": True,
            "notes": "64x64\u4e0d\u900f\u660e\u590d\u5408\u56fe",
        }]}
        self.assertEqual(app.required_asset_visual_errors(composite_manifest, production), [])

        tight = production / "item_tight_sprite.png"
        tight.write_bytes(rgba_png(256, 256, (4, 4, 252, 252)))
        tight_manifest = {"schema": 1, "assets": [{
            "id": "item_tight_sprite", "filename": tight.name,
            "delivery": "file", "source": "prd", "required": True,
            "notes": "256x256\u900f\u660ePNG",
        }]}
        self.assertEqual(app.required_asset_visual_errors(tight_manifest, production), [])

        plate = production / "ui_title_plate.png"
        plate.write_bytes(rgba_png(100, 50, (15, 10, 85, 40)))
        plate_manifest = {"schema": 1, "assets": [{
            "id": "ui_title_plate", "filename": plate.name,
            "delivery": "file", "source": "ui", "required": True,
            "renderMode": "nine-slice",
            "nineSlice": {"left": 15, "right": 15, "top": 10, "bottom": 10},
            "notes": "100x50 PNG\uff0c\u65e0\u5b57\u6807\u9898\u5e95\u677f",
        }]}
        self.assertEqual(app.required_asset_visual_errors(plate_manifest, production), [])

        plate.write_bytes(rgba_png(100, 50, (20, 10, 90, 40)))
        errors = app.required_asset_visual_errors(plate_manifest, production)
        self.assertTrue(any("horizontally asymmetric" in error for error in errors))

        def rgba_png_with_flat_cap(width, height):
            rows = bytearray()
            for y in range(height):
                rows.append(0)
                for x in range(width):
                    left_flat = 4 <= x < 50 and 8 <= y < 42
                    right_body = 50 <= x < 90 and 8 <= y < 42
                    right_tip = 90 <= x < 96 and 15 <= y < 35
                    visible = left_flat or right_body or right_tip
                    rows.extend((255, 128, 0, 255 if visible else 0))
            ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
            return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr)
                    + png_chunk(b"IDAT", zlib.compress(bytes(rows))) + png_chunk(b"IEND", b""))

        plate.write_bytes(rgba_png_with_flat_cap(100, 50))
        errors = app.required_asset_visual_errors(plate_manifest, production)
        self.assertTrue(any("cap profiles are asymmetric" in error for error in errors))

        def rgba_png_with_fragment(width, height):
            rows = bytearray()
            for y in range(height):
                rows.append(0)
                for x in range(width):
                    visible = (20 <= x < 90 and 10 <= y < 40) or (2 <= x < 8 and 12 <= y < 38)
                    rows.extend((255, 128, 0, 255 if visible else 0))
            ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
            return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr)
                    + png_chunk(b"IDAT", zlib.compress(bytes(rows))) + png_chunk(b"IEND", b""))

        plate.write_bytes(rgba_png_with_fragment(100, 50))
        errors = app.required_asset_visual_errors(plate_manifest, production)
        self.assertTrue(any("detached visible fragment" in error for error in errors))

        level_item = production / "level_04_b3_item.png"
        level_item.write_bytes(rgba_png_with_fragment(100, 50))
        level_manifest = {"schema": 1, "assets": [{
            "id": "level_04_b3_item", "filename": level_item.name,
            "delivery": "file", "source": "prd", "required": True,
            "notes": "透明 PNG 关卡物品",
        }]}
        errors = app.required_asset_visual_errors(level_manifest, production)
        self.assertTrue(any("sprite contains a detached visible fragment" in error for error in errors))

    def test_ui_approval_waits_for_production_approval_before_new_build(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"), str(root / "CocosCreator.exe"),
                self.row["design"], "ui_review", "review", 1, "", 0, str(root),
            ))
            app.Handler.apply_action(None, db, {"id": self.row["id"], "attempt": "1", "action": "approve_ui"})
            after_ui = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            self.assertEqual(after_ui["status"], "production_queued")
            self.assertEqual(after_ui["attempt"], 1)

            app.write_json(app.production_run_path(after_ui, "v0.1") / "production-summary.json", {
                "art": {"required": False}, "motion": {"required": False, "mode": "none"},
            })
            db.execute("UPDATE jobs SET status='production_review' WHERE id=?", (self.row["id"],))
            app.Handler.apply_action(None, db, {"id": self.row["id"], "attempt": "1", "action": "approve_production"})
            after_production = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            self.assertEqual(after_production["status"], "queued")
            self.assertEqual(after_production["attempt"], 2)

    def test_production_approval_resumes_missing_animation_or_audio_instead_of_error(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"), str(root / "CocosCreator.exe"),
                self.row["design"], "ui_review", "review", 1, "", 0, str(root),
            ))
            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "approve_ui",
            })
            db.execute("UPDATE jobs SET status='production_review' WHERE id=?", (self.row["id"],))

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "approve_production",
            })

            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            self.assertEqual(updated["status"], "production_queued")
            self.assertEqual(updated["attempt"], 1)
            self.assertIn("动画或音效尚未完成", updated["note"])

    def test_production_approval_rechecks_asset_visual_contract(self):
        root = Path(self.row["root"])
        production = root / "03_assets/v0.1/production"
        production.mkdir(parents=True)
        app.write_json(production / "required-assets.json", {"schema": 1, "assets": []})
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"), str(root / "CocosCreator.exe"),
                self.row["design"], "production_review", "review", 1, "", 0, str(root),
            ))
            app.write_json(app.production_run_path(self.row, "v0.1") / "production-summary.json", {
                "art": {"required": True}, "motion": {"required": False, "mode": "none"},
            })
            with patch.object(app, "required_asset_visual_errors", return_value=[
                "ui_button_primary.png: nine-slice cap profiles are asymmetric and may be clipped",
            ]):
                with self.assertRaisesRegex(ValueError, "素材批准失败"):
                    app.Handler.apply_action(None, db, {
                        "id": self.row["id"], "attempt": "1", "action": "approve_production",
                    })

            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            self.assertEqual(updated["status"], "production_review")

    def test_standard_development_requires_ui_and_production_approvals(self):
        root = Path(self.row["root"])

        self.assertEqual(app.missing_development_stage(self.row), "production_queued")
        with self.assertRaisesRegex(RuntimeError, "美术、动画和音效"):
            app.require_development_inputs(self.row)

        (root / "02_ui/v0.1/approval.json").unlink()
        self.assertEqual(app.missing_development_stage(self.row), "ui_queued")

        app.write_json(root / "02_ui/v0.1/approval.json", {"status": "approved"})
        app.write_json(app.production_run_path(self.row, "v0.1") / "approval.json", {
            "status": "approved",
        })
        self.assertIsNone(app.missing_development_stage(self.row))

    def test_development_returns_to_current_prd_level_design_before_ui(self):
        root = Path(self.row["root"])
        revised = root / "01_product/prd/v0.2"
        revised.mkdir(parents=True)
        (revised / "PRD.md").write_text("# Revised game", encoding="utf-8")
        app.write_json(revised / "approval.json", {"status": "approved"})

        self.assertEqual(app.missing_development_stage(self.row), "level_queued")
        with self.assertRaisesRegex(RuntimeError, "关卡设计"):
            app.require_development_inputs(self.row)

    def test_modified_levels_may_keep_stable_ids_without_being_rejected(self):
        previous = {"levels": [{"id": 1, "parameters": {"timeLimitSec": None}}]}
        current = {"levels": [{"id": 1, "parameters": {"timeLimitSec": 60}}]}
        change = {
            "changeType": "rebalance", "preservedLevelIds": [1], "modifiedLevelIds": [1],
            "addedLevelIds": [], "requiredUiChanges": [], "requiredAssetChanges": [],
        }

        self.assertEqual(app.level_continuity_errors(previous, current, change), [])

    def test_asset_usage_filter_only_applies_to_matching_approved_build_inputs(self):
        root = Path(self.row["root"])
        usage_entries = [{"assetId": "player", "status": "used"}]

        self.assertFalse(app.should_filter_production_assets(self.row, "v0.1", usage_entries))

        app.write_json(app.production_run_path(self.row, "v0.1") / "approval.json", {
            "status": "approved",
        })
        app.write_json(app.folders(self.row)[0] / "input-manifest.json", {
            "ui_version": "v0.0",
        })
        self.assertFalse(app.should_filter_production_assets(self.row, "v0.1", usage_entries))

        app.write_json(app.folders(self.row)[0] / "input-manifest.json", {
            "ui_version": "v0.1",
        })
        self.assertTrue(app.should_filter_production_assets(self.row, "v0.1", usage_entries))

    def test_retry_routes_legacy_build_back_to_missing_production(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "review",
                "legacy build", 3, "", 0, str(root),
            ))

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "3", "action": "retry",
                "feedback": "补齐尚未完成的制作流程",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "production_queued")
        self.assertEqual(updated["attempt"], 3)
        self.assertIn("素材", updated["note"])

    def test_explicit_development_retry_cannot_be_rerouted_by_existing_ui_pages(self):
        root = Path(self.row["root"])
        app.write_json(app.production_run_path(self.row, "v0.1") / "approval.json", {
            "status": "approved",
        })
        screens = app.ui_run_path(self.row, "v0.1") / "pages-workspace/screens"
        screens.mkdir(parents=True)
        for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"):
            (screens / name).write_bytes(b"existing")
        app.write_json(app.ui_run_path(self.row, "v0.1") / "failure.json", {
            "stage": "ui_pages_design",
        })

        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "blocked",
                "development failed", 2, "", 0, str(root),
            ))

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "2", "action": "retry_development",
                "feedback": "reuse completed code and continue the Cocos build",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "queued")
        self.assertEqual(updated["attempt"], 3)
        self.assertNotEqual(updated["status"], "ui_pages_queued")

    def test_development_chat_submission_immediately_queues_incremental_build(self):
        root = Path(self.row["root"])
        engine = root / "06_cocos/game"
        (engine / "assets").mkdir(parents=True)
        app.write_json(app.production_run_path(self.row, "v0.1") / "approval.json", {
            "status": "approved", "version": "v0.1",
        })
        current_run = root / "10_runs/development/build-021"
        app.write_json(current_run / "result.json", {"summary": "existing build"})

        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(engine),
                str(root / "CocosCreator.exe"), self.row["design"], "blocked",
                "QA failed", 21, "", 0, str(root),
            ))
            handler = object.__new__(app.Handler)
            handler.record_chat(db, {
                "id": self.row["id"], "attempt": "21", "scope": "development",
                "version": "build-021", "target": "development",
                "message": "提高飞牌速度并调整第 8 关牌列。",
                "referenceMode": "element", "repairMethod": "auto",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "queued")
        self.assertEqual(updated["attempt"], 22)
        self.assertEqual(Path(updated["project"]), engine)
        self.assertIn("提高飞牌速度", updated["feedback"])
        records = app.conversations({**self.row, "root": str(root)})
        self.assertEqual(records[-1]["status"], "execution_queued")
        self.assertIn("build-022", records[-1]["message"])

    def test_development_chat_during_active_build_runs_automatically_after_terminal_state(self):
        root = Path(self.row["root"])
        engine = root / "06_cocos/game"
        (engine / "assets").mkdir(parents=True)
        app.write_json(app.production_run_path(self.row, "v0.1") / "approval.json", {
            "status": "approved", "version": "v0.1",
        })
        app.write_json(root / "10_runs/development/build-024/result.json", {
            "summary": "existing build",
        })

        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(engine),
                str(root / "CocosCreator.exe"), self.row["design"], "test",
                "QA running", 24, "", 0, str(root),
            ))
            handler = object.__new__(app.Handler)
            handler.record_chat(db, {
                "id": self.row["id"], "attempt": "24", "scope": "development",
                "version": "build-024", "target": "development",
                "message": "增加独立灰盒测试入口。",
                "referenceMode": "element", "repairMethod": "auto",
            })
            active = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            db.execute("UPDATE jobs SET status='blocked' WHERE id=?", (self.row["id"],))

        self.assertEqual(active["status"], "test")
        self.assertEqual(active["attempt"], 24)
        self.assertTrue(app.development_change_queue_path(active).is_file())
        self.assertTrue(app.schedule_pending_development_change(self.row["id"]))

        with app.connect() as db:
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual(updated["status"], "queued")
        self.assertEqual(updated["attempt"], 25)
        self.assertIn("灰盒测试入口", updated["feedback"])
        self.assertFalse(app.development_change_queue_path(updated).exists())

    def test_graybox_chat_during_active_build_keeps_next_build_in_graybox_mode(self):
        root = Path(self.row["root"])
        engine = root / "06_cocos/game"
        (engine / "assets").mkdir(parents=True)
        app.write_development_mode(self.row, "graybox")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(engine),
                str(root / "CocosCreator.exe"), self.row["design"], "test",
                "graybox QA running", 1, "", 0, str(root),
            ))
            row = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            app.queue_development_change(
                row, "qa", "build-001", "qa", "第 3 关减少一列并加快点击反馈。",
            )
            db.execute("UPDATE jobs SET status='blocked' WHERE id=?", (self.row["id"],))

        self.assertTrue(app.schedule_pending_development_change(self.row["id"]))
        with app.connect() as db:
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["attempt"], 2)
        self.assertEqual(app.development_build_mode(updated), "graybox")
        self.assertIn("继续灰盒增量修改", updated["feedback"])
        self.assertIn("不接入正式 UI、美术、动画和音效", updated["feedback"])

    def test_qa_failure_can_return_to_production_and_invalidates_old_approval(self):
        root = Path(self.row["root"])
        production_run = app.production_run_path(self.row, "v0.1")
        app.write_json(production_run / "approval.json", {
            "status": "approved", "version": "v0.1",
        })

        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "blocked",
                "QA visual fidelity failed", 5, "", 0, str(root),
            ))

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "5", "action": "retry_production",
                "feedback": "Replace the progress bar and locked category card assets",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "production_queued")
        self.assertEqual(updated["attempt"], 5)
        self.assertFalse((production_run / "approval.json").exists())
        archives = list((production_run / "retry-history").glob("*/previous-approval.json"))
        self.assertEqual(len(archives), 1)
        self.assertIn("Replace the progress bar", updated["feedback"])
        request, archive = app.latest_production_retry_request(production_run)
        self.assertEqual(request["feedback"], "Replace the progress bar and locked category card assets")
        self.assertEqual(archive, archives[0].parent)

    def test_production_retry_targets_must_be_explicit_and_contracted(self):
        manifest = {
            "schema": 1,
            "assets": [{
                "id": "ui_category_card", "filename": "ui_category_card.png",
                "delivery": "file", "source": "ui", "required": True,
            }],
        }
        valid = {
            "schema": 1, "artRequired": True,
            "reason": "Match the approved category frame",
            "assets": [{
                "assetId": "ui_category_card", "filename": "ui_category_card.png",
                "reason": "The approved UI has a different border and fill",
            }],
        }
        self.assertEqual(app.production_retry_target_errors(manifest, valid), [])

        invalid = {
            "schema": 1, "artRequired": True, "assets": [{
                "assetId": "unapproved_asset", "filename": "unapproved_asset.png", "reason": "replace",
            }],
        }
        errors = app.production_retry_target_errors(manifest, invalid)
        self.assertTrue(any("不在批准合同" in error for error in errors))

    def test_failed_ui_asset_qa_creates_target_scoped_repair_request(self):
        report = {
            "schema": 1, "passed": False,
            "defects": [{
                "id": "QA-START-02", "severity": "major", "page": "start.png",
                "expected": "approved cat", "actual": "different cat",
                "assetIds": ["hero_cat"], "evidence": "assembly/start.png",
            }, {
                "id": "QA-START-03", "severity": "minor", "page": "start.png",
                "expected": "approved shadow", "actual": "lighter shadow",
                "assetIds": ["hero_shadow"], "evidence": "assembly/start.png",
            }],
            "repairTargets": [{
                "assetId": "hero_cat", "filename": "hero_cat.png",
                "reason": "restore the approved silhouette",
            }, {
                "assetId": "hero_shadow", "filename": "hero_shadow.png",
                "reason": "darken the shadow",
            }],
        }

        version, run, archive, request = app.queue_ui_asset_qa_repair(
            self.row, report, automatic=True,
        )

        self.assertEqual(version, "v0.1")
        self.assertEqual(len(request["repairTargets"]), 1)
        self.assertEqual(request["repairTargets"][0]["assetId"], "hero_cat")
        self.assertIn("hero_cat.png", request["feedback"])
        self.assertNotIn("hero_shadow.png", request["feedback"])
        self.assertEqual(request["qaFingerprint"], app.ui_asset_qa_fingerprint(report))
        changed_report = {
            **report,
            "defects": [{
                **report["defects"][0],
                "actual": "different cat after first repair",
            }],
        }
        self.assertNotEqual(
            app.ui_asset_qa_fingerprint(report),
            app.ui_asset_qa_fingerprint(changed_report),
        )
        self.assertEqual(
            app.ui_asset_qa_gate_signature(report),
            app.ui_asset_qa_gate_signature(changed_report),
        )
        changed_assets = {
            **report,
            "defects": [{
                **report["defects"][0],
                "assetIds": ["hero_cat_v2"],
            }],
        }
        self.assertNotEqual(
            app.ui_asset_qa_gate_signature(report),
            app.ui_asset_qa_gate_signature(changed_assets),
        )
        regrouped_report = {
            **report,
            "defects": [{
                **report["defects"][0],
                "assetIds": ["hero_cat", "hero_shadow"],
            }, {
                **report["defects"][0],
                "id": "QA-START-04",
                "assetIds": ["hero_shadow"],
            }],
        }
        combined_report = {
            **report,
            "defects": [{
                **report["defects"][0],
                "assetIds": ["hero_shadow", "hero_cat"],
            }],
        }
        self.assertEqual(
            app.ui_asset_qa_gate_signature(regrouped_report),
            app.ui_asset_qa_gate_signature(combined_report),
        )
        self.assertIn("只返修", request["feedback"])
        self.assertEqual(app.read_json(archive / "request.json"), request)
        self.assertEqual(app.latest_production_retry_request(run)[0], request)

    def test_ui_asset_qa_automatic_repair_ignores_minor_only_targets(self):
        report = {
            "schema": 1,
            "passed": False,
            "defects": [{
                "id": "QA-MINOR-01",
                "severity": "minor",
                "page": "start.png",
                "expected": "slightly darker shadow",
                "actual": "shadow is light",
                "assetIds": ["hero_shadow"],
                "evidence": "assembly/start.png",
            }],
            "repairTargets": [{
                "assetId": "hero_shadow",
                "filename": "hero_shadow.png",
                "reason": "darken the shadow",
            }],
        }

        with self.assertRaisesRegex(ValueError, "repairTargets"):
            app.queue_ui_asset_qa_repair(self.row, report, automatic=True)
        self.assertEqual(
            app.ui_asset_qa_auto_repair_block_reason(report), "minor_only",
        )

    def test_ui_asset_qa_automatic_repair_is_capped_by_scope_and_attempts(self):
        report = {
            "passed": False,
            "defects": [{
                "severity": "major",
                "assetIds": ["asset_a", "asset_b", "asset_c", "asset_d"],
            }],
            "repairTargets": [],
        }
        self.assertEqual(
            app.ui_asset_qa_auto_repair_block_reason(report), "too_many_targets",
        )
        report["defects"][0]["assetIds"] = ["asset_a"]
        self.assertEqual(app.ui_asset_qa_auto_repair_block_reason(report), "")
        self.assertEqual(
            app.ui_asset_qa_auto_repair_block_reason(report, {"attempts": 1}),
            "attempt_limit",
        )

    def test_qa_repair_can_extend_contract_with_new_split_layer(self):
        assets = Path(self.temp.name) / "repair-assets"
        assets.mkdir()
        Image.new("RGBA", (32, 24), (255, 120, 20, 255)).save(assets / "hero_cat_paws.png")
        manifest = {"schema": 1, "assets": [{
            "id": "hero_cat", "filename": "hero_cat.png", "delivery": "file",
            "source": "ui", "required": True, "renderMode": "sprite", "nineSlice": None,
        }]}
        targets = [{
            "assetId": "hero_cat_paws", "filename": "hero_cat_paws.png",
            "reason": "QA requires the paws in front of the cards",
        }]

        added, errors = app.extend_asset_contract_for_qa_repair(manifest, targets, assets)

        self.assertEqual(errors, [])
        self.assertEqual(added[0]["dimensions"], [32, 24])
        self.assertEqual(added[0]["renderMode"], "sprite")
        self.assertEqual(app.required_asset_manifest_errors(manifest, False), [])

    def test_final_approval_rejects_standard_build_without_production_approval(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "review",
                "legacy build", 3, "", 0, str(root),
            ))

            with self.assertRaisesRegex(RuntimeError, "美术、动画和音效"):
                app.Handler.apply_action(None, db, {
                    "id": self.row["id"], "attempt": "3", "action": "approve",
                })

    def test_manual_stop_blocks_task_preserves_failure_record_and_requests_termination(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"),
                str(root / "CocosCreator.exe"), self.row["design"], "queued",
                "waiting", 1, "", 0, str(root),
            ))
            with patch.object(app, "request_task_stop") as stop:
                app.Handler.apply_action(None, db, {
                    "id": self.row["id"], "attempt": "1", "action": "stop_task",
                })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            event = db.execute(
                "SELECT status,note FROM events WHERE job=? ORDER BY rowid DESC", (self.row["id"],)
            ).fetchone()

        stop.assert_called_once_with(self.row["id"])
        self.assertEqual(updated["status"], "blocked")
        self.assertIn("手动停止", updated["note"])
        self.assertEqual(event["status"], "blocked")
        failure = app.read_json(app.folders(updated)[0] / "failure.json")
        self.assertEqual(failure["type"], "TaskCancelled")
        self.assertEqual(failure["stage"], "queued")
        self.assertTrue(failure["retryable"])

    def test_stop_request_marks_only_the_requested_job_and_terminates_its_process(self):
        process = object()
        job_id = self.row["id"]
        with app.TASK_PROCESS_LOCK:
            app.ACTIVE_TASK_PROCESSES[job_id] = process
            app.CANCELLED_TASKS.discard(job_id)
        try:
            with patch.object(app, "terminate_process_tree") as terminate:
                app.request_task_stop(job_id)
            terminate.assert_called_once_with(process)
            self.assertTrue(app.task_cancelled(job_id))
        finally:
            with app.TASK_PROCESS_LOCK:
                app.ACTIVE_TASK_PROCESSES.pop(job_id, None)
                app.CANCELLED_TASKS.discard(job_id)

    def test_adjusting_approved_ui_requires_feedback_and_preserves_version(self):
        root = Path(self.row["root"])
        user_reference = root / "layout-reference.jpg"
        user_reference.write_bytes(b"reference")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"), str(root / "CocosCreator.exe"),
                self.row["design"], "review", "review", 1, "", 0, str(root),
            ))

            with self.assertRaisesRegex(ValueError, "UI"):
                app.Handler.apply_action(None, db, {
                    "id": self.row["id"], "attempt": "1", "action": "start_ui", "feedback": "",
                })

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "start_ui",
                "feedback": "调整收纳篮层级和桌面物品布局",
                "reference": str(user_reference),
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "ui_queued")
        self.assertIn("v0.1", updated["note"])
        self.assertIn("调整现有 UI", updated["note"])
        self.assertIn("调整收纳篮层级", updated["feedback"])
        self.assertEqual(app.approved_ui_version(updated), "v0.1")
        staged = root / "10_runs/ui/v0.2/inputs/user-reference.jpg"
        self.assertTrue(staged.is_file())
        request = app.read_json(root / "10_runs/ui/v0.2/inputs/request.json")
        self.assertEqual(request["referenceMode"], "element")
        self.assertIn("参考图", updated["note"])

    def test_legacy_approved_ui_can_enter_production_without_reapproval(self):
        root = Path(self.row["root"])
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", "# Test game", str(root / "template"), str(root / "CocosCreator.exe"),
                self.row["design"], "blocked", "interrupted", 3, "", 0, str(root),
            ))
            app.Handler.apply_action(None, db, {"id": self.row["id"], "attempt": "3", "action": "start_production"})
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            self.assertEqual(updated["status"], "production_queued")
            self.assertEqual(updated["attempt"], 3)

    def test_production_activity_distinguishes_active_and_waiting_steps(self):
        row = {**self.row, "status": "art_design"}
        run = app.production_run_path(row, "v0.1")
        run.mkdir(parents=True)
        (run / "art.log").write_text("generating asset", encoding="utf-8")
        history = [{"time": app.time.time() - 5, "status": "art_design", "note": "started"}]
        activity = app.production_activity(row, history)
        self.assertEqual(activity["steps"][0]["state"], "active")
        self.assertEqual(activity["steps"][1]["state"], "waiting")
        self.assertGreater(activity["logBytes"], 0)
        self.assertFalse(activity["failed"])

    def test_stopped_production_can_resume_same_ui_version_before_qa(self):
        root = Path(self.row["root"])
        run = app.production_run_path(self.row, "v0.1")
        app.write_json(run / "failure.json", {"stage": "art_design", "type": "TaskCancelled"})
        workspace = run / "workspace"
        workspace.mkdir()
        artifact = workspace / "saved-art-work.json"
        app.write_json(artifact, {"progress": "saved"})
        with app.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT, title TEXT, brief TEXT, project TEXT, cocos TEXT, "
                       "design TEXT, status TEXT, note TEXT, attempt INTEGER, feedback TEXT, "
                       "auto_retries INTEGER, root TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs WHERE id=?", (self.row["id"],))
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], self.row["title"], self.row["brief"], "", "", self.row["design"],
                "blocked", "", 6, "existing feedback", 0, str(root),
            ))
            row = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
            self.assertTrue(app.production_activity(row, [])["stopped"])
            request = {"id": self.row["id"], "attempt": "6"}
            with self.assertRaisesRegex(ValueError, "正式素材合同还未完成"):
                app.Handler.apply_action(None, db, {**request, "action": "run_ui_asset_qa"})
            app.Handler.apply_action(None, db, {**request, "action": "start_production"})
            resumed = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()
        self.assertEqual((resumed["status"], resumed["attempt"]), ("production_queued", 6))
        self.assertEqual(app.approved_ui_version(resumed), "v0.1")
        self.assertEqual(resumed["feedback"], "existing feedback")
        self.assertTrue(artifact.is_file())

    def test_main_agent_review_blocks_missing_deliverables(self):
        report = Path(self.temp.name) / "main-review.json"
        with self.assertRaisesRegex(RuntimeError, "主 Agent 验收未通过"):
            app.main_agent_review(report, "task-1", "开发 Agent", [
                ("脚本存在", True, "scripts/"),
                ("场景存在", False, "scenes/"),
            ], "ready")
        saved = app.read_json(report)
        self.assertEqual(saved["result"], "返工")
        self.assertEqual(saved["defects"], ["场景存在"])

    def test_graybox_development_review_accepts_independent_graybox_sources(self):
        workspace = Path(self.temp.name) / "graybox-workspace"
        graybox = workspace / "assets" / "graybox"
        graybox.mkdir(parents=True)
        (graybox / "GrayboxEntry.ts").write_text("export class GrayboxEntry {}", encoding="utf-8")
        (graybox / "Graybox.scene").write_text("[]", encoding="utf-8")

        checks = app.development_source_checks(workspace, graybox=True)

        self.assertEqual([item[0] for item in checks], ["灰盒玩法脚本已交付", "独立灰盒场景已交付"])
        self.assertTrue(all(item[1] for item in checks))

    def test_graybox_review_accepts_current_versioned_scene_and_script(self):
        workspace = Path(self.temp.name) / "versioned-graybox-workspace"
        script = workspace / "assets/game/scripts/Build030Graybox.ts"
        scene = workspace / "assets/game/scenes/graybox-build-030.scene"
        script.parent.mkdir(parents=True)
        scene.parent.mkdir(parents=True)
        script.write_text("export class Build030Graybox {}", encoding="utf-8")
        scene.write_text("[]", encoding="utf-8")
        scene_uuid = "ec84e91d-1041-436f-acee-47b07d479c6b"
        app.write_json(scene.with_name(scene.name + ".meta"), {"uuid": scene_uuid})
        (scene.parent / "main.scene").write_text("[]", encoding="utf-8")

        sources = app.graybox_source_paths(workspace, "build-030")
        checks = app.development_source_checks(workspace, graybox=True, graybox_sources=sources)

        self.assertEqual(sources, (script, scene))
        self.assertTrue(all(passed for _, passed, _ in checks))
        self.assertEqual([evidence for _, _, evidence in checks], [
            "assets/game/scripts/Build030Graybox.ts", "assets/game/scenes/graybox-build-030.scene",
        ])
        self.assertEqual(app.graybox_scene_uuid(scene), scene_uuid)
        self.assertEqual(app.graybox_source_paths(workspace, "build-031"), (None, None))

    def test_standard_development_review_does_not_accept_graybox_sources(self):
        workspace = Path(self.temp.name) / "standard-workspace"
        graybox = workspace / "assets" / "graybox"
        graybox.mkdir(parents=True)
        (graybox / "GrayboxEntry.ts").write_text("export class GrayboxEntry {}", encoding="utf-8")
        (graybox / "Graybox.scene").write_text("[]", encoding="utf-8")

        checks = app.development_source_checks(workspace, graybox=False)

        self.assertFalse(any(item[1] for item in checks))

    def test_development_handoff_makes_ui_and_asset_contract_explicit(self):
        production_input = Path(self.temp.name) / "production-input"
        production_input.mkdir()
        manifest = {"assets": [{
            "assetId": "item_apple",
            "input": "art-assets/item_apple.png",
            "mustUse": True,
            "delivery": "file",
            "sourceSize": {"width": 256, "height": 256},
            "notes": "transparent sprite",
        }]}

        handoff = app.write_development_handoff(self.row, production_input, manifest)

        content = handoff.read_text(encoding="utf-8")
        self.assertIn("approved-ui-screens/gameplay.png", content)
        self.assertIn("UI 视觉验收门槛：`90%`", content)
        self.assertIn("坐标、尺寸、比例、间距、层级和安全区", content)
        self.assertIn("item_apple", content)
        self.assertIn("256×256", content)
        self.assertIn("本版没有单独的参考图说明", content)
        self.assertNotIn("`reference-brief.md`", content)

        (production_input / "reference-brief.md").write_text("设计说明", encoding="utf-8")
        content = app.write_development_handoff(self.row, production_input, manifest).read_text(encoding="utf-8")
        self.assertIn("补充读取 `reference-brief.md`", content)

    def test_ui_visual_fidelity_enforces_score_and_structural_checks(self):
        reference = Path(self.temp.name) / "reference.png"
        actual = Path(self.temp.name) / "actual.png"
        workspace = Path(self.temp.name) / "workspace"
        qa = Path(self.temp.name) / "qa"
        workspace.mkdir()
        qa.mkdir()
        reference.write_bytes(b"reference")
        actual.write_bytes(b"actual")

        def fake_run(command, cwd, log, timeout, **kwargs):
            output = Path(command[command.index("-o") + 1])
            app.write_json(output, {
                "score": 89,
                "passed": True,
                "layoutMatch": True,
                "hierarchyMatch": True,
                "assetPlacementMatch": True,
                "safeAreaMatch": True,
                "summary": "close but below threshold",
                "criticalDefects": [],
            })

        with patch.object(app, "png_dimensions", return_value=(430, 850)), \
                patch.object(app, "codex_executable", return_value="codex"), \
                patch.object(app, "run_command", side_effect=fake_run):
            review = app.review_ui_visual_fidelity(reference, actual, qa, workspace)

        self.assertFalse(review["passed"])
        self.assertEqual(review["score"], 89)
        self.assertEqual(review["threshold"], 90)
        self.assertEqual(app.read_json(qa / "visual-fidelity.json")["passed"], False)

    def test_ui_visual_fidelity_rejects_dimension_mismatch_without_model(self):
        reference = Path(self.temp.name) / "reference.png"
        actual = Path(self.temp.name) / "actual.png"
        workspace = Path(self.temp.name) / "workspace"
        qa = Path(self.temp.name) / "qa"
        workspace.mkdir()
        qa.mkdir()
        reference.write_bytes(b"reference")
        actual.write_bytes(b"actual")

        with patch.object(app, "png_dimensions", side_effect=[(430, 850), (430, 764)]), \
                patch.object(app, "run_command") as run:
            review = app.review_ui_visual_fidelity(reference, actual, qa, workspace)

        self.assertFalse(review["passed"])
        self.assertEqual(review["score"], 0)
        run.assert_not_called()

    def test_combined_ui_page_fidelity_requires_every_page_to_pass(self):
        passed_page = {
            "score": 94,
            "passed": True,
            "criticalDefects": [],
        }
        failed_page = {
            "score": 72,
            "passed": False,
            "criticalDefects": ["玩法棋盘位置和尺寸与定稿不同。"],
        }

        combined = app.combine_ui_page_fidelity({
            "首页": passed_page,
            "游戏页": failed_page,
        })

        self.assertFalse(combined["passed"])
        self.assertEqual(combined["score"], 72)
        self.assertIn("首页 94%（通过）", combined["summary"])
        self.assertIn("游戏页 72%（不通过）", combined["summary"])
        self.assertEqual(
            combined["criticalDefects"],
            ["游戏页：玩法棋盘位置和尺寸与定稿不同。"],
        )

    def test_combined_ui_page_fidelity_uses_lowest_passing_score(self):
        combined = app.combine_ui_page_fidelity({
            "首页": {"score": 96, "passed": True, "criticalDefects": []},
            "游戏页": {"score": 91, "passed": True, "criticalDefects": []},
        })

        self.assertTrue(combined["passed"])
        self.assertEqual(combined["score"], 91)
        self.assertEqual(combined["criticalDefects"], [])

    def test_screenshot_readiness_rejects_uniform_loading_frame(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "loading.png"
            Image.new("RGB", (430, 850), "#333333").save(path)
            self.assertFalse(app.screenshot_has_rendered_content(path))

    def test_screenshot_readiness_and_change_detect_rendered_transition(self):
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "home.png"
            second = Path(folder) / "gameplay.png"
            home = Image.new("RGB", (100, 100), "#65b9e8")
            gameplay = Image.new("RGB", (100, 100), "#65b9e8")
            for x in range(20, 80):
                for y in range(20, 80):
                    home.putpixel((x, y), (238, 165, 63))
                    gameplay.putpixel((x, y), (38, 91, 131))
            home.save(first)
            gameplay.save(second)
            self.assertTrue(app.screenshot_has_rendered_content(first))
            self.assertGreater(app.screenshot_change_ratio(first, second), 0.05)

    def test_start_page_clicks_cover_middle_and_lower_cta_positions(self):
        self.assertEqual(app.QA_START_CLICK_POINTS[0], (0.50, 0.56))
        self.assertIn((0.50, 0.78), app.QA_START_CLICK_POINTS)
        self.assertGreaterEqual(len(app.QA_START_CLICK_POINTS), 5)

    def test_graybox_qa_does_not_require_approved_ui_fidelity(self):
        with patch.object(app, "project_production_mode", return_value="prototype"):
            self.assertFalse(app.qa_requires_ui_fidelity({}))
        with patch.object(app, "project_production_mode", return_value="standard"):
            self.assertTrue(app.qa_requires_ui_fidelity({}))

    def test_graybox_manifest_excludes_formal_ui_art_motion_and_audio(self):
        root = Path(self.row["root"])
        (root / "04_motion/tween.json").write_text("{}", encoding="utf-8")
        (root / "05_audio/click.mp3").write_bytes(b"audio")
        app.write_development_mode(self.row, "graybox")

        manifest = app.save_input_manifest(self.row)

        self.assertEqual(manifest["development_mode"], "graybox")
        self.assertEqual(manifest["missing_optional_inputs"], [])
        self.assertEqual(
            {item["kind"] for item in manifest["files"]},
            {"prd", "approval", "level_design", "level_plan", "level_change_plan"},
        )
        self.assertFalse(app.qa_requires_ui_fidelity(self.row))

    def test_retry_graybox_creates_next_build_without_formal_production_gate(self):
        root = Path(self.row["root"])
        template = root / "template"
        (template / "assets").mkdir(parents=True)
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(template),
                str(root / "CocosCreator.exe"), self.row["design"], "blocked",
                "development failed", 1, "", 0, str(root),
            ))

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "retry_graybox",
                "feedback": "只验证玩法，不使用正式素材和声音。",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "queued")
        self.assertEqual(updated["attempt"], 2)
        self.assertEqual(app.development_build_mode(updated), "graybox")
        self.assertIn("不接入正式 UI", updated["note"])

    def test_generic_development_retry_preserves_current_graybox_mode(self):
        root = Path(self.row["root"])
        template = root / "template"
        (template / "assets").mkdir(parents=True)
        app.write_development_mode(self.row, "graybox")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(template),
                str(root / "CocosCreator.exe"), self.row["design"], "blocked",
                "graybox review failed", 1, "", 0, str(root),
            ))

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "retry_development",
                "feedback": "修复当前灰盒玩法。",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "queued")
        self.assertEqual(updated["attempt"], 2)
        self.assertEqual(app.development_build_mode(updated), "graybox")
        self.assertIn("纯灰盒测试", updated["note"])

    def test_approved_graybox_routes_standard_project_to_ui_design(self):
        root = Path(self.row["root"])
        app.write_development_mode(self.row, "graybox")
        with app.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
                status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM events")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                self.row["id"], "Test", self.row["brief"], str(root / "template"),
                str(root / "CocosCreator.exe"), "", "review",
                "graybox ready", 1, "", 0, str(root),
            ))

            app.Handler.apply_action(None, db, {
                "id": self.row["id"], "attempt": "1", "action": "approve_graybox",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (self.row["id"],)).fetchone()

        self.assertEqual(updated["status"], "ui_queued")
        self.assertIn("灰盒 build-001 已通过", updated["note"])
        approval = app.read_json(root / "10_runs/development/build-001/graybox-approval.json")
        self.assertEqual(approval["nextStage"], "ui_queued")
        self.assertTrue((root / "10_runs/ui/v0.2/inputs/request.json").is_file())

    def test_convert_prototype_keeps_legacy_graybox_and_queues_formal_ui(self):
        root = Path(self.row["root"])
        row = {**self.row, "status": "review", "attempt": 6}
        profile = {**app.project_profile(row), "productionMode": "prototype", "productionModeLabel": "快速原型"}
        app.write_json(root / "project-profile.json", profile)
        run, workspace, output, _ = app.folders(row)
        script = workspace / "assets" / "CatGame.ts"
        script.parent.mkdir(parents=True)
        script.write_text("export class CatGame {}", encoding="utf-8")
        (workspace / "settings").mkdir()
        (output / "game").mkdir(parents=True)
        (output / "game" / "index.html").touch()
        self.assertFalse(app.development_mode_path(row).exists())

        with app.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT, title TEXT, brief TEXT, project TEXT, cocos TEXT, "
                       "design TEXT, status TEXT, note TEXT, attempt INTEGER, feedback TEXT, "
                       "auto_retries INTEGER, root TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs WHERE id=?", (row["id"],))
            db.execute("DELETE FROM events WHERE job=?", (row["id"],))
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                row["id"], row["title"], row["brief"], str(workspace), str(root / "CocosCreator.exe"), "",
                "review", "graybox ready", 6, "", 0, str(root),
            ))
            app.Handler.apply_action(None, db, {
                "id": row["id"], "attempt": "6", "action": "convert_prototype",
            })
            updated = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()

        self.assertEqual((updated["status"], updated["attempt"]), ("ui_queued", 6))
        self.assertEqual(app.project_production_mode(updated), "standard")
        self.assertEqual(app.project_profile(updated)["formalProductionBase"], "build-006")
        self.assertEqual(app.development_build_mode(updated), "graybox")
        self.assertEqual(app.read_json(run / "graybox-approval.json")["build"], "build-006")
        self.assertEqual(script.read_text(encoding="utf-8"), "export class CatGame {}")
        standard_build = {**dict(updated), "attempt": 7}
        self.assertEqual(app.development_build_mode(standard_build), "standard")
        self.assertEqual(app.prepare_development_workspace(standard_build, workspace), "reused")

    def test_delete_failed_attempt_removes_only_version_storage(self):
        with tempfile.TemporaryDirectory() as folder:
            row = {"root": folder, "attempt": 3}
            targets = app.failed_attempt_storage_paths(row, 1)
            for target in targets:
                target.mkdir(parents=True, exist_ok=True)
                (target / "payload.bin").write_bytes(b"x" * 16)
            app.write_json(targets[0] / "failure.json", {"message": "failed"})
            current = Path(folder) / "10_runs/development/build-003"
            current.mkdir(parents=True)
            (current / "keep.txt").write_text("keep", encoding="utf-8")

            result = app.delete_failed_attempt(row, 1)

            self.assertGreaterEqual(result["bytes"], 80)
            self.assertTrue(all(not target.exists() for target in targets))
            self.assertTrue((current / "keep.txt").is_file())
            self.assertEqual(app.deleted_attempt_numbers(row), {1})

    def test_delete_failed_attempt_rejects_current_build(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "历史构建"):
                app.delete_failed_attempt({"root": folder, "attempt": 2}, 2)

    def test_package_cleanup_preserves_engine_and_build_history(self):
        root = Path(self.row["root"])
        row = {**self.row, "attempt": 6, "status": "review"}
        for number in range(1, 7):
            _, _, output, qa = app.folders({**row, "attempt": number})
            (output / "game").mkdir(parents=True)
            (output / "game/index.html").touch()
            if number == 2:
                app.write_json(qa / "review.json", {"result": "通过"})
        app.write_json(root / "project-profile.json", {"formalProductionBase": "build-003"})
        app.write_json(root / "10_runs/development/build-004/graybox-approval.json", {"status": "approved"})
        workspace = app.folders(row)[1]
        source = workspace / "assets/logic.ts"
        source.parent.mkdir(parents=True)
        source.write_text("existing project", encoding="utf-8")
        run = root / "10_runs/development/build-001"
        app.write_json(run / "git-version.json", {"commit": "existing-commit"})
        duplicate = workspace / "build-validation/build-001/web-final/web-mobile"
        (duplicate / "src").mkdir(parents=True)
        (duplicate / "index.html").touch()
        (duplicate / "src/settings.json").touch()
        browser = workspace / "temp/edge-cdp"
        (browser / "Default").mkdir(parents=True)
        (browser / "Local State").touch()
        with app.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT, title TEXT, brief TEXT, project TEXT, cocos TEXT, "
                       "design TEXT, status TEXT, note TEXT, attempt INTEGER, feedback TEXT, "
                       "auto_retries INTEGER, root TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
            db.execute("DELETE FROM jobs WHERE id=?", (row["id"],))
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                row["id"], row["title"], row["brief"], str(workspace), "", "",
                row["status"], "", row["attempt"], "", 0, str(root),
            ))
            request = {"id": row["id"], "attempt": "6"}
            plan = app.Handler.apply_action(None, db, {**request, "action": "preview_package_cleanup"})
            self.assertEqual(set(plan["paths"]), {
                "07_builds/build-001/web",
                duplicate.relative_to(root).as_posix(),
                browser.relative_to(root).as_posix(),
            })
            with self.assertRaisesRegex(ValueError, "重新预览"):
                app.Handler.apply_action(None, db, {**request, "action": "cleanup_packages", "plan": "invalid"})
            result = app.Handler.apply_action(None, db, {**request, "action": "cleanup_packages", "plan": plan["plan"]})
        self.assertEqual(result, {"removed": plan["paths"], "skipped": []})
        self.assertTrue(source.is_file())
        self.assertTrue((run / "git-version.json").is_file())
        for number in range(2, 7):
            self.assertTrue((root / f"07_builds/build-{number:03d}/web/game/index.html").is_file())


if __name__ == "__main__":
    unittest.main()
