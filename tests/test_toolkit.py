import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "toolkit"))
from catalog import Catalog
from diagnostics import check_profile, probe
from transaction import install, rollback


class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog(os.environ.get("TOOLKIT_PAYLOAD", ROOT / "toolkit/payload.zip"))

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = Path(directory.name) / "Тест профиля"
        self.profile.mkdir()
        self.patch = self.profile / "cordis.patch.yml"
        self.original = b"# personal\r\n- insert: []\r\n"
        self.patch.write_bytes(self.original)
        self.cli = Path(directory.name)/"dsh"
        self.cli.write_text("#!/bin/sh\nprintf '0.2.2-rc.5\\n'\n")
        self.cli.chmod(stat.S_IRWXU)
        if os.name == "nt":
            self.cli = self.cli.with_suffix(".cmd")
            self.cli.write_bytes(b"@echo off\r\necho 0.2.2-rc.5\r\n")

    def apply(self, *choices, hook=None):
        return install(self.profile, self.catalog, choices, lambda: probe(self.cli), hook)

    def test_every_preset_team_and_research(self):
        self.assertEqual((len(self.catalog.names),len(self.catalog.teams)), (56,10))
        for choice in self.catalog.choices:
            with self.subTest(choice=choice):
                _, files = self.catalog.plan(self.profile, [choice], {}, self.original)
                self.assertTrue(files["cordis.patch.yml"].startswith(self.original))
        self.apply(*self.catalog.choices)
        self.assertIn("preset-research", self.patch.read_text(encoding="utf8"))

    def test_add_repeat_rollback(self):
        self.apply("review")
        first = self.patch.read_bytes()
        self.assertIn("уже", self.apply("review"))
        self.apply("team/debug")
        self.assertIn("preset-astra-6-2", self.patch.read_text(encoding="utf8"))
        rollback(self.profile)
        self.assertEqual(self.patch.read_bytes(), first)
        rollback(self.profile)
        self.assertEqual(self.patch.read_bytes(), self.original)

    def test_selected_update(self):
        name = "local-plugins/ptc-astra/index.mjs"
        original = self.catalog.assets[name]
        self.apply("astra")
        with patch.dict(self.catalog.assets, {name:original+b"\\n// updated version\\n"}):
            self.apply("astra")
            self.assertEqual((self.profile/name).read_bytes(), self.catalog.assets[name])
        rollback(self.profile)
        self.assertEqual((self.profile/name).read_bytes(), original)

    def test_unselected_update(self):
        self.apply("astra")
        own = self.profile/"local-plugins/ptc-astra/index.mjs"
        own.write_text("личная редакция")
        self.apply("review")
        self.assertEqual(own.read_text(), "личная редакция")
        with self.assertRaisesRegex(ValueError, "Локальные изменения"):
            self.apply("astra")

    def test_conflicts(self):
        self.patch.write_text("- insert:\n    - id: preset-review\n")
        with self.assertRaisesRegex(ValueError,"Конфликт"):
            self.apply("review")
        self.patch.write_bytes(self.original)
        self.apply("review")
        module = self.profile/"local-plugins/ptc-astra/delegation-budget.mjs"
        module.write_text("личная правка")
        for op in [lambda: self.apply("review"), lambda: rollback(self.profile)]:
            with self.assertRaises(ValueError):
                op()
            self.assertEqual(module.read_text(), "личная правка")

    def test_failure_and_interrupt(self):
        for exception in [OSError, KeyboardInterrupt]:
            def fail(_):
                raise exception()
            with self.assertRaises(exception):
                self.apply("review",hook=fail)
            if exception is KeyboardInterrupt:
                rollback(self.profile)
            self.assertEqual(self.patch.read_bytes(), self.original)

    def test_recovery_keeps_prior_completed_install(self):
        self.apply("review")
        previous = self.patch.read_bytes()
        def interrupt(_):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.apply("astra", hook=interrupt)
        self.assertIn("прерванная", rollback(self.profile))
        self.assertEqual(self.patch.read_bytes(), previous)
        rollback(self.profile)
        self.assertEqual(self.patch.read_bytes(), self.original)

    def test_mnemon_only_and_rollback(self):
        meta = self.profile/"node_modules/dsh-mnemon/package.json"
        meta.parent.mkdir(parents=True)
        meta.write_text('{"name":"dsh-mnemon","version":"0.5.52"}')
        original = b"""- id: main
  config: {model: personal}
- id: mnemon
  name: dsh-mnemon
  config:
    recallMode: guided
    writebackMode: guided
    recallQuality: {policy: strict-v1}
    idleReviewMs: 5000
    idleReview: {minIntervalMs: 10000, maxPerSession: 1}
    taskAgentModel: {mode: fixed, provider: old, model: old}
"""
        self.patch.write_bytes(original)
        install(self.profile,self.catalog,[],lambda:probe(self.cli),mnemon=True)
        result = self.patch.read_bytes()
        for token in (b"personal",b"guided",b"strict-v1",b"deepseek-flash",b"120000",b"900000",b"maxPerSession: 4"):
            self.assertIn(token, result)
        self.assertNotIn(b"preset-", result)
        rollback(self.profile)
        self.assertEqual(self.patch.read_bytes(), original)
        meta.write_text('{"name":"dsh-mnemon","version":"unknown"}')
        with self.assertRaises(ValueError):
            install(self.profile,self.catalog,[],lambda:probe(self.cli),mnemon=True)

    def test_incompatible_files_manifest(self):
        path = self.profile/"node_modules/@deepseek-ai/dsh-files/package.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"name":"@deepseek-ai/dsh-files","version":"0.7.0"}')
        with self.assertRaisesRegex(ValueError, "0.7.0"):
            check_profile(self.profile)
        self.assertEqual(self.patch.read_bytes(), self.original)

    def test_compatibility(self):
        from subprocess import CompletedProcess
        from diagnostics import ImportFailure
        for output in ["0.3.0-rc.1", "DSH Files 0.7.0", "unknown"]:
            with patch("diagnostics.subprocess.run",return_value=CompletedProcess([],0,output,"")):
                with self.assertRaises(ValueError):
                    self.apply("review")
        with patch("diagnostics.subprocess.run",return_value=CompletedProcess([],0,"0.2.2-rc.5","skipping profile bundle")):
            with self.assertRaises(ImportFailure):
                self.apply("review")
        self.assertFalse((self.profile/".netkach-backups").exists())
