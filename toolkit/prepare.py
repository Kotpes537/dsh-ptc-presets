"""Build an offline payload from the pinned repository inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import presets

RESEARCH_FILES = ("index.mjs", "contract.md", "skills/dsh-research-manager/SKILL.md",
                  "skills/dsh-research-manager/references/routes.md")


def prepare(archive, output):
    lock, catalog = presets.spec()
    template = (presets.PRESETS / "ptc.patch.yml.in").read_text(encoding="utf8")
    tracked = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "presets/local-plugins/"]).decode().splitlines()
    names = [p.removeprefix("presets/") for p in tracked if p.endswith(".mjs") or "/skills/" in p]
    routing = "local-plugins/ptc-astra/smart-routing.mjs"
    if (presets.PRESETS / routing).is_file():
        names.append(routing)
    files = {name: (presets.PRESETS / name).read_bytes() for name in names}
    by_preset = {row["id"]: [item["target"] for item in presets.prompt_targets(template, [row["id"]], lock["prompts"])]
                 for row in catalog}
    with ZipFile(archive) as package:
        for item in lock["prompts"]:
            content = package.read(item["target"])
            if hashlib.sha256(content).hexdigest() != item["sha256"]:
                raise ValueError(item["target"])
            files[item["target"]] = content
    for relative in RESEARCH_FILES:
        name = "local-plugins/research-manager/" + relative
        files[name] = (ROOT / "addons/research-manager" / name).read_bytes()
    meta = dict(presets=catalog, teams=presets.teams_for(catalog), template=template,
                prompts=by_preset, files={n: hashlib.sha256(b).hexdigest() for n,b in files.items()})
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", ZIP_DEFLATED) as package:
        package.writestr("catalogue.json", json.dumps(meta, ensure_ascii=False))
        for name, content in sorted(files.items()):
            package.writestr(name, content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        archive = args.archive or Path(directory) / "portable.zip"
        if not args.archive:
            presets.build(archive, None)
        prepare(archive, args.output)
