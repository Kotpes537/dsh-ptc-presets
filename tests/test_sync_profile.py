"""Checks for updating a migrated DSH 0.3 profile without touching local delegation."""

from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from scripts import presets, sync_profile

HAS_YAML = sync_profile.yaml is not None
DIGEST = sync_profile.sha256


def build_template(version, path_variant="old"):
    return f"""# Тестовый шаблон {version}
- insert:
    - id: preset-astra
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: astra
        name: "Astra"
        description: "Astra {version}"
        plugins:
          - id: tool-registry-ptc
            name: '@deepseek-ai/dsh-tool-registry-ptc'
            config:
              allowedAgentPresets: [ review ]
          - id: tool-document
            name: '@deepseek-ai/dsh-tool-document'

- insert:
    - id: ptc-model-delegation-budget
      name: '__DSH_PROFILE_URI__/local-plugins/ptc-astra/delegation-budget.mjs?v=2'

# BEGIN DSH PTC WORKFLOW
- insert:
    - id: preset-general
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: general
        name: "Workflow {version}"
        order: 2.20
        plugins:
          - &shared-skill
            id: skill-filesystem
            name: '@deepseek-ai/dsh-skill-filesystem'
            config:
              watch: false
              customSkillDirs: ["__DSH_PROFILE_PATH__/local-plugins/ptc-workflow/skills"]
              allowedAgentPresets: [ review ]
          - *shared-skill
          - id: workflow-instructions
            name: "__DSH_PROFILE_URI__/local-plugins/ptc-workflow/index.mjs?v=4"
    # END DSH PTC WORKFLOW
"""


def make_archive(path, template, assets, catalog=("astra", "general")):
    members = {"ptc.patch.yml.in": template.encode("utf-8"), **assets}
    manifest = {
        "schemaVersion": 1,
        "dshVersion": presets.DSH_VERSION,
        "sourceRevision": "a" * 40,
        "presets": [{"id": item, "name": item} for item in catalog],
        "selectedPresets": None,
        "files": [{"path": name, "sha256": DIGEST(data)} for name, data in sorted(members.items())],
    }
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for name, data in members.items():
            archive.writestr(name, data)


@unittest.skipUnless(HAS_YAML, "PyYAML is required for profile sync tests")
class SyncProfileTests(unittest.TestCase):
    def make_case(self, root, *, tamper_shared=False, tamper_local=False, assets_extra=None,
                  template_version="2", local_presets=False, split_helpers=False, extra_preset=False, rename_anchor=False):
        profile = root / "profiles" / "test profile"
        astra = profile / "local-plugins" / "ptc-astra"
        workflow = profile / "local-plugins" / "ptc-workflow"
        astra.mkdir(parents=True)
        (workflow / "skills" / "dsh-long-task").mkdir(parents=True)

        local = {
            "local-plugins/ptc-astra/delegation-budget.mjs": b"export const delegation = 'v2 local';\n",
            "local-plugins/ptc-astra/high-max.mjs": b"export const highMax = 'v2 local';\n",
            "local-plugins/ptc-astra/smart-routing.mjs": b"export const planner = 'v2 local';\n",
            "local-plugins/ptc-astra/index.mjs": b"export const stockIndex = 'v1';\n",
            "local-plugins/ptc-astra/planner-v2.mjs": b"export const extra = 'v2 only';\n",
            "local-plugins/ptc-workflow/index.mjs": b"export const workflow = 'v1';\n",
            "local-plugins/ptc-workflow/skills/dsh-long-task/SKILL.md": b"skill v1\n",
        }
        for target, data in local.items():
            destination = profile / target
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)

        old_template = build_template("1", "Old")
        old_rendered = sync_profile.render_template(old_template, profile)
        if local_presets:
            self.assertEqual(old_rendered.count("allowedAgentPresets: [ review ]"), 2)
            if split_helpers:
                old_rendered = old_rendered.replace(
                    "allowedAgentPresets: [ review ]",
                    "allowedAgentPresets: [ local-helper, review ]",
                    1,
                )
                old_rendered = old_rendered.replace(
                    "allowedAgentPresets: [ review ]",
                    "allowedAgentPresets: [ local-second, review ]",
                    1,
                )
            else:
                old_rendered = old_rendered.replace(
                    "allowedAgentPresets: [ review ]",
                    "allowedAgentPresets: [ local-helper, local-second, review ]",
                )
            local_entries = """    - id: preset-local-helper
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: local-helper
        name: "Local Helper"
        order: 99
        plugins:
          - *shared-skill
          - id: local-helper-boundary
            name: "file:///local/helpers/local-helper.mjs"
    - id: preset-local-second
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: local-second
        name: "Local Second"
        description: >-
          Local text ending with a hash line
          #
        order: 99
        plugins:
          - *shared-skill
"""
            marker = "    # END DSH PTC WORKFLOW"
            self.assertEqual(old_rendered.count(marker), 1)
            old_rendered = old_rendered.replace(marker, local_entries + marker)
        research = """    # BEGIN DSH RESEARCH MANAGER
- insert:
    - id: preset-research
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: research
        name: "Research Manager"
        plugins:
          - *shared-skill
          - id: research-instructions
            name: "__DSH_PROFILE_URI__/local-plugins/research-manager/index.mjs"
# END DSH RESEARCH MANAGER
"""
        personal = """# Личный заголовок профиля
- id: personal-setting
  config:
    keep: "без изменений"
"""
        ending = """- id: agent-default-model
  config:
    provider: deepseek-account
    model: deepseek-flash
    reasoningEffort: high

# END Media Manager (local)
"""
        patch_path = profile / "cordis.patch.yml"
        patch_text = personal + "\n" + old_rendered + "\n\n" + sync_profile.render_template(research, profile) + "\n" + ending
        patch_path.write_bytes(patch_text.replace("\n", "\r\n").encode("utf-8"))

        assets = {
            "local-plugins/ptc-astra/delegation-budget.mjs": b"export const stock = 'new';\n",
            "local-plugins/ptc-astra/high-max.mjs": b"export const stock = 'new';\n",
            "local-plugins/ptc-astra/smart-routing.mjs": b"export const stock = 'new';\n",
            "local-plugins/ptc-astra/index.mjs": b"export const stockIndex = 'v2';\n" if tamper_shared else local["local-plugins/ptc-astra/index.mjs"],
            "local-plugins/ptc-workflow/index.mjs": b"export const workflow = 'v2';\n",
            "local-plugins/ptc-workflow/skills/dsh-long-task/SKILL.md": b"skill v2\n",
            "local-plugins/ptc-workflow/new-prompt.md": b"new prompt\n",
        }
        if tamper_local:
            (workflow / "index.mjs").write_bytes(b"export const workflow = 'my unknown edit';\n")
        if assets_extra:
            assets.update(assets_extra)
        archive = root / "release.zip"
        new_template = build_template(template_version)
        catalog = ["astra", "general"]
        if extra_preset:
            extra_block = """    - id: preset-new-model
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: new-model
        name: "New Model"
        order: 2.99
        plugins:
          - *shared-skill
"""
            marker = "    # END DSH PTC WORKFLOW"
            self.assertEqual(new_template.count(marker), 1)
            new_template = new_template.replace(marker, extra_block + marker)
            catalog.append("new-model")
        if rename_anchor:
            new_template = new_template.replace("&shared-skill", "&renamed-skill").replace("*shared-skill", "*renamed-skill")
        make_archive(archive, new_template, assets, catalog=tuple(catalog))
        old_hashes = {target: DIGEST(data) for target, data in local.items()}
        return profile, archive, local, old_hashes

    def _load_patch(self, text):
        loader = sync_profile.update_prompts_yaml_loader()
        document = sync_profile.yaml.load(text, Loader=loader)
        return document, sync_profile._preset_map(document)

    def _allowed_lists(self, document):
        found = []

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "allowedAgentPresets" and isinstance(value, list):
                        found.append(value)
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(document)
        return found

    def _write_job(self, job, pending, new_patch):
        for target, data in pending.items():
            destination = job / "new" / target
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        (job / "new" / "cordis.patch.yml").write_bytes(new_patch)

    def test_rc3_template_uses_current_plugin_names(self):
        template = (presets.PRESETS / "ptc.patch.yml.in").read_text(encoding="utf-8")
        self.assertEqual(presets.DSH_VERSION, "0.3.0-rc.3")
        for old in ("tool-executor-ptc", "dsh-tool-executor-ptc", "tool-office", "dsh-tool-office"):
            self.assertNotIn(old, template)
        for current in ("tool-registry-ptc", "dsh-tool-registry-ptc", "tool-document", "dsh-tool-document"):
            self.assertIn(current, template)

    def test_update_preserves_delegation_personal_settings_and_aliases(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, local, old_hashes = self.make_case(root)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, new_patch, pending = sync_profile.analyze(profile, archive)
            self.assertTrue(plan["ok"], plan["conflicts"])
            self.assertTrue(plan["patchChanged"])
            self.assertEqual({item["target"] for item in plan["files"]}, {
                "local-plugins/ptc-workflow/index.mjs",
                "local-plugins/ptc-workflow/skills/dsh-long-task/SKILL.md",
                "local-plugins/ptc-workflow/new-prompt.md",
            })
            preserved = {item["target"] for item in plan["preserved"]}
            self.assertIn("local-plugins/ptc-astra/delegation-budget.mjs", preserved)
            self.assertIn("local-plugins/ptc-astra/high-max.mjs", preserved)
            self.assertIn("local-plugins/ptc-astra/smart-routing.mjs", preserved)
            self.assertIn("local-plugins/ptc-astra/planner-v2.mjs", preserved)

            job = root / "job"
            for target, data in pending.items():
                destination = job / "new" / target
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
            (job / "new" / "cordis.patch.yml").write_bytes(new_patch)
            before_patch = (profile / "cordis.patch.yml").read_bytes()
            backup = sync_profile.apply_update(job, plan)
            after_patch = (profile / "cordis.patch.yml").read_bytes()
            self.assertEqual((backup / "cordis.patch.yml").read_bytes(), before_patch)
            self.assertEqual((backup / "local-plugins/ptc-workflow/index.mjs").read_bytes(), local["local-plugins/ptc-workflow/index.mjs"])
            self.assertIn(b"\r\n", after_patch)
            text = after_patch.decode("utf-8")
            self.assertIn('name: "Workflow 2"', text)
            self.assertNotIn("Workflow Old", text)
            self.assertIn('# Личный заголовок профиля\n- id: personal-setting\n  config:\n    keep: "без изменений"', text.replace("\r\n", "\n"))
            self.assertIn("# BEGIN DSH RESEARCH MANAGER", text)
            self.assertIn("# END DSH RESEARCH MANAGER", text)
            self.assertIn("    # END DSH PTC WORKFLOW", text)
            self.assertIn("reasoningEffort: high", text)
            self.assertIn("# END Media Manager (local)", text)
            for target, expected in local.items():
                if target.startswith("local-plugins/ptc-astra/"):
                    self.assertEqual((profile / target).read_bytes(), expected, target)
            self.assertEqual((profile / "local-plugins/ptc-workflow/index.mjs").read_bytes(), b"export const workflow = 'v2';\n")
            self.assertEqual((profile / "local-plugins/ptc-workflow/skills/dsh-long-task/SKILL.md").read_bytes(), b"skill v2\n")
            self.assertEqual((profile / "local-plugins/ptc-workflow/new-prompt.md").read_bytes(), b"new prompt\n")
            # The Research Manager block is textually unchanged; its shared alias follows
            # the path of the copied profile through the updated managed anchor.
            doc = text.replace("\r\n", "\n")
            self.assertIn(f'customSkillDirs: ["{profile.as_posix()}/local-plugins/ptc-workflow/skills"]', doc)

            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                again, new_patch_again, pending_again = sync_profile.analyze(profile, archive)
            self.assertTrue(again["ok"])
            self.assertFalse(again["changed"])
            self.assertIsNone(new_patch_again)
            self.assertEqual(pending_again, {})

    def test_local_presets_and_their_allowlist_entries_survive_update(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, local, old_hashes = self.make_case(root, local_presets=True)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, new_patch, pending = sync_profile.analyze(profile, archive)
            self.assertTrue(plan["ok"], plan["conflicts"])
            self.assertTrue(plan["patchChanged"])
            self.assertEqual(plan["presetIds"], ["astra", "general"])
            before = (profile / "cordis.patch.yml").read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            new_patch_text = new_patch.decode("utf-8-sig")
            old_doc, old_map = self._load_patch(before)
            new_doc, new_map = self._load_patch(new_patch_text)
            self.assertIn('name: "Workflow 2"', new_patch_text)
            self.assertEqual(new_patch_text.count("- id: preset-local-helper"), 1)
            self.assertEqual(new_patch_text.count("- id: preset-local-second"), 1)
            self.assertLess(new_patch_text.index("- id: preset-local-second"), new_patch_text.index("# END DSH PTC WORKFLOW"))
            for key in ("preset-local-helper", "preset-local-second"):
                self.assertEqual(new_map[key], old_map[key])
            lists = self._allowed_lists(new_doc)
            self.assertGreaterEqual(len(lists), 2)
            for items in lists:
                self.assertEqual(items[:2], ["local-helper", "local-second"])
                self.assertIn("review", items)

            job = root / "job"
            self._write_job(job, pending, new_patch)
            sync_profile.apply_update(job, plan)
            after = (profile / "cordis.patch.yml").read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            after_doc, after_map = self._load_patch(after)
            self.assertIn('name: "Workflow 2"', after)
            for key in ("preset-local-helper", "preset-local-second"):
                self.assertEqual(after_map[key], old_map[key])
            self.assertIn("Local text ending with a hash line\n          #", after)

            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                again, again_patch, again_pending = sync_profile.analyze(profile, archive)
            self.assertTrue(again["ok"], again["conflicts"])
            self.assertFalse(again["changed"])
            self.assertIsNone(again_patch)
            self.assertEqual(again_pending, {})

    def test_local_allowlist_permissions_stay_within_their_old_blocks(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, local, old_hashes = self.make_case(root, local_presets=True, split_helpers=True)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, new_patch, _ = sync_profile.analyze(profile, archive)
            self.assertTrue(plan["ok"], plan["conflicts"])
            text = new_patch.decode("utf-8-sig")
            blocks, _, _ = sync_profile._managed_blocks(text, ["astra", "general"])
            loader = sync_profile.update_prompts_yaml_loader()
            astra_lists = self._allowed_lists(sync_profile.yaml.load(blocks["astra"], Loader=loader))
            rest_lists = self._allowed_lists(sync_profile.yaml.load(blocks["rest"], Loader=loader))
            self.assertTrue(astra_lists and rest_lists)
            self.assertTrue(all("local-helper" in items for items in astra_lists))
            self.assertTrue(all("local-second" not in items for items in astra_lists))
            self.assertTrue(all("local-second" in items for items in rest_lists))
            self.assertTrue(all("local-helper" not in items for items in rest_lists))

    def test_archive_can_add_a_new_managed_preset(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, local, old_hashes = self.make_case(root, extra_preset=True)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, new_patch, pending = sync_profile.analyze(profile, archive)
            self.assertTrue(plan["ok"], plan["conflicts"])
            self.assertTrue(plan["patchChanged"])
            self.assertEqual(plan["presetIds"], ["astra", "general", "new-model"])
            _, new_map = self._load_patch(new_patch.decode("utf-8-sig"))
            self.assertEqual(new_map["preset-new-model"]["config"]["name"], "New Model")
            self.assertEqual(new_map["preset-general"]["config"]["name"], "Workflow 2")
            job = root / "job"
            self._write_job(job, pending, new_patch)
            sync_profile.apply_update(job, plan)
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                again, again_patch, again_pending = sync_profile.analyze(profile, archive)
            self.assertTrue(again["ok"], again["conflicts"])
            self.assertFalse(again["changed"])
            self.assertIsNone(again_patch)
            self.assertEqual(again_pending, {})

    def test_local_preset_without_matching_anchor_blocks_update(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, local, old_hashes = self.make_case(root, local_presets=True, rename_anchor=True)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            before = (profile / "cordis.patch.yml").read_bytes()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                with self.assertRaisesRegex(ValueError, "Локальные пресеты несовместимы"):
                    sync_profile.analyze(profile, archive)
            self.assertEqual((profile / "cordis.patch.yml").read_bytes(), before)

    def test_shared_delegation_change_requires_manual_review(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, _, old_hashes = self.make_case(root, tamper_shared=True)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, _, _ = sync_profile.analyze(profile, archive)
            self.assertFalse(plan["ok"])
            self.assertTrue(any(item["target"] == "local-plugins/ptc-astra/index.mjs" for item in plan["conflicts"]))
            self.assertTrue(all(item["target"].startswith("local-plugins/ptc-astra/") for item in plan["conflicts"]))

    def test_unknown_local_edit_blocks_update(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, _, old_hashes = self.make_case(root, tamper_local=True)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, _, _ = sync_profile.analyze(profile, archive)
            self.assertFalse(plan["ok"])
            self.assertEqual([item["target"] for item in plan["conflicts"]], ["local-plugins/ptc-workflow/index.mjs"])

    def test_changed_file_after_planning_blocks_whole_batch(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, _, old_hashes = self.make_case(root)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, new_patch, pending = sync_profile.analyze(profile, archive)
            job = root / "job"
            for target, data in pending.items():
                destination = job / "new" / target
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
            (job / "new" / "cordis.patch.yml").write_bytes(new_patch)
            changed = profile / "local-plugins/ptc-workflow/skills/dsh-long-task/SKILL.md"
            changed.write_bytes(b"edit during preparation")
            before = (profile / "cordis.patch.yml").read_bytes()
            with self.assertRaisesRegex(ValueError, "изменился после подготовки"):
                sync_profile.apply_update(job, plan)
            self.assertEqual(changed.read_bytes(), b"edit during preparation")
            self.assertEqual((profile / "local-plugins/ptc-workflow/index.mjs").read_bytes(), b"export const workflow = 'v1';\n")
            self.assertEqual((profile / "cordis.patch.yml").read_bytes(), before)
            self.assertFalse((profile / "local-plugins/ptc-workflow/new-prompt.md").exists())

    def test_worker_applies_when_dsh_is_closed_and_reports_restart(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            profile, archive, local, old_hashes = self.make_case(root)
            known = lambda _root, target: {old_hashes[target]} if target in old_hashes else set()
            with patch.object(sync_profile, "_known_hashes", side_effect=known):
                plan, new_patch, pending = sync_profile.analyze(profile, archive)
            job = root / "job"
            for target, data in pending.items():
                destination = job / "new" / target
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
            (job / "new" / "cordis.patch.yml").write_bytes(new_patch)
            plan["app"] = "C:/Program Files/fake/DeepSeek Harness.exe"
            plan["waitSeconds"] = 10
            (job / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            launched = SimpleNamespace(pid=4242)
            with patch.object(sync_profile, "desktop_running", return_value=False) as running, \
                 patch.object(sync_profile.subprocess, "Popen", return_value=launched) as popen:
                sync_profile.worker(job)
            running.assert_called()
            self.assertEqual(popen.call_args.args[0], [str(Path(plan["app"]))])
            result = json.loads((job / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "installed")
            self.assertEqual(result["restart"], "started")
            self.assertEqual(result["pid"], 4242)
            self.assertTrue(result["patchChanged"])
            self.assertEqual(len(result["updated"]), 3)
            self.assertEqual((profile / "local-plugins/ptc-workflow/index.mjs").read_bytes(), b"export const workflow = 'v2';\n")
            self.assertEqual((profile / "local-plugins/ptc-astra/delegation-budget.mjs").read_bytes(), local["local-plugins/ptc-astra/delegation-budget.mjs"])


if __name__ == "__main__":
    unittest.main()
