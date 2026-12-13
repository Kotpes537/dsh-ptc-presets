"""Read only explicitly packaged resources and resolve a user's selection."""
import hashlib
import json
import posixpath
from pathlib import Path
import re
from zipfile import ZipFile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addons" / "research-manager"))
from install import render as research_block

START = "# BEGIN NETKACH TOOLKIT"
END = "# END NETKACH TOOLKIT"
TEAM_SLOT = "allowedAgentPresets: [ review ]"
RESEARCH = "research-manager"


class Catalog:
    def __init__(self, archive):
        with ZipFile(archive) as package:
            self.meta = json.loads(package.read("catalogue.json"))
            self.assets = {}
            for name, digest in self.meta["files"].items():
                content = package.read(name)
                if hashlib.sha256(content).hexdigest() != digest:
                    raise ValueError(f"Повреждён ресурс {name}")
                self.assets[name] = content
        self.teams = self.meta["teams"]
        self.names = {row["id"]: row["name"] for row in self.meta["presets"]}
        self.choices = {**self.names, **{"team/" + k: "Команда " + k for k in self.teams},
                        RESEARCH: "Research Manager"}

    def resolve(self, choices):
        selected = set(choices)
        if unknown := selected.difference(self.choices):
            raise ValueError(f"Неизвестный компонент {sorted(unknown)}")
        if RESEARCH in selected:
            selected.add("team/research")
        for name, team in self.teams.items():
            if "team/" + name in selected:
                selected.update([team["lead"], *team["subagents"]])
        if selected:
            selected.add("review")
        if selected.intersection(self.names) - {"astra", "review"}:
            selected.add("general")
        return selected

    def plan(self, profile, choices, old, original):
        selected = self.resolve(choices)
        if not selected:
            raise ValueError("Выберите хотя бы один компонент.")
        ids = selected.intersection(self.names)
        blocks = dict(old.get("blocks", {}))
        pattern = r"(?ms)^    - id: ([\w-]+)\n.*?(?=^    - id: |^- insert:|\Z)"
        for match in re.finditer(pattern, self.meta["template"]):
            key = match[1]
            if key.removeprefix("preset-") in ids or key == "ptc-model-delegation-budget":
                blocks[key] = match[0].rstrip()
        team_ids = sorted(set(old.get("teams", [])) | {k for k in self.teams if "team/"+k in selected})
        members = list(dict.fromkeys(["review", *(v for k in team_ids for v in self.teams[k]["subagents"])]))
        def render(key):
            return blocks[key].replace(TEAM_SLOT, "allowedAgentPresets: [ " + ", ".join(members) + " ]")
        keys = ["ptc-model-delegation-budget", *("preset-"+k for k in self.names)]
        body = "".join("- insert:\n" + render(k) + "\n" for k in keys if k in blocks)
        # Both placeholders occur inside quoted YAML scalars in the upstream template.
        body = body.replace("__DSH_PROFILE_URI__", profile.as_uri().replace("'", "%27"))
        body = body.replace("__DSH_PROFILE_PATH__", json.dumps(profile.as_posix(), ensure_ascii=False)[1:-1])
        research = old.get("research", False) or RESEARCH in selected
        if research:
            body += research_block(body, profile)
        block = (START + "\n" + body + END + "\n").encode()
        before = old.get("block", "").encode()
        if before:
            if original.count(before) != 1:
                raise ValueError("Установленный блок изменён. Сверьте профиль с резервной копией.")
            prefix, suffix = original.split(before)
        else:
            prefix, suffix = original, b""
        elsewhere = (prefix + suffix).decode("utf-8-sig")
        if START in elsewhere or END in elsewhere:
            raise ValueError("Конфликт границ установленного блока.")
        import yaml
        def ids_in(node):
            pending, visited, ids_found = [node], set(), set()
            while pending:
                item = pending.pop()
                if item is None or id(item) in visited:
                    continue
                visited.add(id(item))
                if isinstance(item, yaml.MappingNode):
                    for k, v in item.value:
                        if getattr(k, "value", None) == "id" and isinstance(v, yaml.ScalarNode):
                            ids_found.add(v.value)
                        pending.append(v)
                elif isinstance(item, yaml.SequenceNode):
                    pending.extend(item.value)
            return ids_found
        collisions = ids_in(yaml.compose(elsewhere)) & (set(blocks) | {k.removeprefix("preset-") for k in blocks} |
                                                         ({"research", "preset-research"} if research else set()))
        if collisions:
            raise ValueError("Конфликт идентификаторов: " + ", ".join(sorted(collisions)))
        if not before and isinstance(node := yaml.compose(elsewhere), yaml.SequenceNode) and not node.value:
            start,end = node.start_mark.index,node.end_mark.index
            text = prefix.decode("utf-8")
            if text[start:end] == "[]":
                prefix = (text[:start]+text[end:]).encode("utf-8")
        if prefix and not prefix.endswith(b"\n"):
            prefix += b"\n"
        patch = prefix + block + suffix
        if not isinstance(yaml.compose(patch), yaml.SequenceNode):
            raise ValueError("Неподдерживаемая структура профиля.")
        module_text = "\n".join(blocks["preset-" + key] for key in ids)
        module_text += "\n" + blocks["ptc-model-delegation-budget"]
        wanted = set()
        pending = re.findall(r"__DSH_PROFILE_URI__/(local-plugins/[\w./-]+\.mjs)", module_text)
        while pending:
            name = pending.pop()
            if name in wanted:
                continue
            wanted.add(name)
            source = self.assets[name].decode()
            imports = re.findall(r"(?:from\s+|import\s*\(?\s*)['\"](\.{1,2}/[^'\"?]+\.mjs)", source)
            pending.extend(posixpath.normpath(posixpath.join(posixpath.dirname(name), item)) for item in imports)
        if "general" in ids:
            wanted.update(n for n in self.assets if "/ptc-workflow/skills/" in n)
        for key in ids:
            wanted.update(self.meta["prompts"].get(key, []))
        if RESEARCH in selected:
            wanted.update(n for n in self.assets if "/research-manager/" in n)
        return ({"blocks": blocks, "teams": team_ids, "research": research, "block": block.decode()},
                {"cordis.patch.yml": patch, **{n: self.assets[n] for n in sorted(wanted)}})
