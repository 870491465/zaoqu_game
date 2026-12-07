import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EDITOR = ROOT / "web" / "game-config-editor.html"
INDEX = ROOT / "web" / "index.html"


class GameConfigEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.editor = EDITOR.read_text(encoding="utf-8")
        cls.index = INDEX.read_text(encoding="utf-8")

    def test_editor_is_a_single_offline_html_file(self):
        self.assertIn("<!doctype html>", self.editor.lower())
        self.assertNotIn("<script src=", self.editor.lower())
        self.assertNotIn("<link rel=\"stylesheet\"", self.editor.lower())
        self.assertNotIn("SecretKey", self.editor)

    def test_editor_covers_all_config_domains_and_gameplay_families(self):
        for domain in ("items", "rewards", "ads", "levels"):
            self.assertIn(f"['{domain}'", self.editor)
        for gameplay_type in ("match3", "puzzle", "logic", "merge", "custom"):
            self.assertIn(f"{gameplay_type}:", self.editor)

    def test_editor_exposes_versioned_mount_protocol(self):
        for message_type in (
            "CONFIG_EDITOR_READY",
            "CONFIG_EDITOR_LOAD",
            "CONFIG_EDITOR_DIRTY",
            "CONFIG_EDITOR_SAVE",
            "CONFIG_EDITOR_VALIDATION",
        ):
            self.assertIn(message_type, self.editor)
        self.assertIn("protocolVersion:EDITOR_PROTOCOL_VERSION", self.editor)

    def test_validation_checks_cross_domain_references(self):
        self.assertIn("itemIds.has(grant.itemId)", self.editor)
        self.assertIn("rewardIds.has(ad.rewardId)", self.editor)
        self.assertIn("itemIds.has(id)", self.editor)
        self.assertIn("adIds.has(id)", self.editor)

    def test_forms_do_not_use_named_property_shadowed_id(self):
        self.assertIn("form.getAttribute('id')", self.editor)
        self.assertNotIn("if(form.id==='entity-form')", self.editor)

    def test_zaoq_mounts_editor_without_external_navigation(self):
        self.assertIn('data-page="config"', self.index)
        self.assertIn('id="config-editor-frame"', self.index)
        self.assertIn("/game-config-editor.html?mode=embedded", self.index)
        self.assertIn("event.source!==frame.contentWindow", self.index)


if __name__ == "__main__":
    unittest.main()
