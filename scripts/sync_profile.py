"""Safely update installed DSH 0.3 presets without overwriting local delegation code."""

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import time
import uuid
from zipfile import BadZipFile, ZipFile

if __package__:
    from . import presets, update_prompts
else:
    import presets
    import update_prompts

try:
    import yaml
except ImportError:  # The build and the public installer do not depend on PyYAML.
    yaml = None


APP = update_prompts.APP
LOCK_PATH = update_prompts.LOCK_PATH
MODULE_ID = "ptc-model-delegation-budget"
# These files belong to the locally installed Smart Delegation 2.0 and its
# previous Astra prompt. The repository stock copies must not replace them.
LOCAL_OVERRIDES = frozenset({
    "local-plugins/ptc-astra/astra-6.2.md",
    "local-plugins/ptc-astra/delegation-budget.mjs",
    "local-plugins/ptc-astra/delegation-policy.mjs",
    "local-plugins/ptc-astra/high-max.mjs",
    "local-plugins/ptc-astra/smart-routing.mjs",
})
ASTRA_PREFIX = "local-plugins/ptc-astra/"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def require_yaml():
    if yaml is None:
        raise ValueError("Для обновления установленного профиля нужен PyYAML. Он уже входит в окружение этой машины.")


def load_archive(path):
    require_yaml()
    files = {}
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        if manifest.get("schemaVersion") != 1:
            raise ValueError("Неизвестная схема manifest.json архива.")
        if manifest.get("dshVersion") != presets.DSH_VERSION:
            raise ValueError(
                f"Архив собран для DSH {manifest.get('dshVersion')}, а этот updater поддерживает {presets.DSH_VERSION}."
            )
        for item in manifest["files"]:
            target = item["path"]
            if not presets.safe_path(target):
                raise ValueError(f"Недопустимый путь в архиве: {target}")
            data = archive.read(target)
            if sha256(data) != item["sha256"]:
                raise ValueError(f"SHA-256 не совпал у файла архива: {target}")
            files[target] = data
    template = files.get("ptc.patch.yml.in")
    if template is None:
        raise ValueError("В архиве отсутствует шаблон патча пресетов.")
    return manifest, template.decode("utf-8"), files


def _mapping_value(node, key):
    if not isinstance(node, yaml.MappingNode):
        return None
    for item_key, value in node.value:
        if isinstance(item_key, yaml.ScalarNode) and item_key.value == key:
            return value
    return None


def _node_start(text, node):
    start = node.start_mark.index
    line_start = text.rfind("\n", 0, start) + 1
    if text[line_start:start] != "- ":
        raise ValueError("Ожидалась запись верхнего уровня вида '- insert:'.")
    return line_start


def _node_end(text, node):
    """Return the node end without trailing comments that belong to the next entry."""
    start = _node_start(text, node)
    raw = text[start:node.end_mark.index].rstrip()
    lines = raw.split("\n")
    # PyYAML includes following comment lines in the previous node's end mark.
    # A comment block separated by a blank line belongs to the next entry.
    index = len(lines) - 1
    while index >= 0 and lines[index].lstrip().startswith("#"):
        index -= 1
    if index < len(lines) - 1 and index >= 0 and not lines[index].strip():
        raw = "\n".join(lines[:index]).rstrip()
    return start + len(raw)


def _managed_category(wrapper_ids, allowed):
    if not wrapper_ids:
        return None
    if wrapper_ids == {MODULE_ID}:
        return "module"
    # A preset group may contain local presets unknown to the archive. Such a
    # group is still managed, and its unknown preset entries are carried over
    # when the archive entries are replaced.
    if not all(value.startswith("preset-") for value in wrapper_ids):
        return None
    known = wrapper_ids & allowed
    if known == {"preset-astra"}:
        return "astra"
    if known:
        return "rest"
    return None


def _entry_text(text, child, next_child, block_end):
    """Return one insert-list entry verbatim, without surrounding separators."""
    start = text.rfind("\n", 0, child.start_mark.index) + 1
    if next_child is not None:
        end = text.rfind("\n", 0, next_child.start_mark.index) + 1
    else:
        end = block_end
    lines = text[start:end].rstrip().splitlines()
    while lines:
        last = lines[-1]
        indent = len(last) - len(last.lstrip(" "))
        if not last.strip() or (last.lstrip().startswith("#") and indent <= 4):
            lines.pop()
            continue
        break
    return "\n".join(lines).rstrip()


def _managed_blocks(text, catalog):
    require_yaml()
    allowed = {f"preset-{item}" for item in catalog} | {MODULE_ID}
    root = yaml.compose(text)
    if not isinstance(root, yaml.SequenceNode):
        raise ValueError("Патч профиля должен быть YAML-последовательностью верхнего уровня.")
    result = {}
    installed = set()
    local_presets = {}
    for node in root.value:
        inserted = _mapping_value(node, "insert")
        if not isinstance(inserted, yaml.SequenceNode):
            continue
        wrapper_ids = []
        for child in inserted.value:
            value = _mapping_value(child, "id")
            if not isinstance(value, yaml.ScalarNode):
                raise ValueError("У вставленной записи профиля отсутствует id.")
            wrapper_ids.append(value.value)
        category = _managed_category(set(wrapper_ids), allowed)
        if category is None:
            continue
        if category in result:
            raise ValueError(f"В профиле несколько групп управляемых пресетов ({category}).")
        start = _node_start(text, node)
        block_end = _node_end(text, node)
        raw = text[start:block_end]
        # Make sure the whole insert list is covered, including nested plugins.
        reparsed = yaml.compose(raw)
        if not isinstance(reparsed, yaml.SequenceNode) or len(reparsed.value) != 1:
            raise ValueError("Не удалось выделить вставленный блок пресетов.")
        result[category] = raw
        children = inserted.value
        for index, (child, wrapper_id) in enumerate(zip(children, wrapper_ids)):
            if wrapper_id.startswith("preset-") and wrapper_id not in allowed:
                next_child = children[index + 1] if index + 1 < len(children) else None
                local_presets.setdefault(category, []).append(
                    (wrapper_id, _entry_text(text, child, next_child, block_end))
                )
            elif wrapper_id.startswith("preset-"):
                installed.add(wrapper_id.removeprefix("preset-"))
    return result, installed, local_presets


def _append_local_presets(raw_block, entries):
    """Append preserved local preset entries to a rendered managed block."""
    if not entries:
        return raw_block
    lines = raw_block.splitlines(keepends=True)
    tail_start = len(lines)
    while tail_start > 0:
        line = lines[tail_start - 1]
        indent = len(line) - len(line.lstrip(" "))
        if not line.strip() or (line.lstrip().startswith("#") and indent <= 4):
            tail_start -= 1
            continue
        break
    head = "".join(lines[:tail_start]).rstrip("\n")
    tail = "".join(lines[tail_start:]).rstrip("\n")
    combined = head + "\n" + "\n".join(entries)
    if tail:
        combined += "\n" + tail
    return combined


def _preserve_local_access(original, payload, catalog):
    """Let each archive block refer to local presets that the same block allowed before."""
    old_blocks, _, local_presets = _managed_blocks(original, catalog)
    local_ids = []
    for entries in local_presets.values():
        for wrapper_id, _ in entries:
            value = wrapper_id.removeprefix("preset-")
            if value not in local_ids:
                local_ids.append(value)
    if not local_ids:
        return payload
    new_blocks, _, _ = _managed_blocks(payload, catalog)
    loader = update_prompts_yaml_loader()
    pattern = re.compile(
        r"(?m)^(?P<prefix> *allowedAgentPresets:[ \t]*\[)(?P<body>[^\]\n]*)(\][ \t]*)$"
    )

    def collect_allowed(node, found):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "allowedAgentPresets" and isinstance(value, list):
                    found.update(item for item in value if item in local_ids)
                collect_allowed(value, found)
        elif isinstance(node, list):
            for value in node:
                collect_allowed(value, found)

    replacements = []
    for category, old_raw in old_blocks.items():
        if category not in new_blocks:
            continue
        allowed_before = set()
        collect_allowed(yaml.load(old_raw, Loader=loader), allowed_before)
        helpers = [value for value in local_ids if value in allowed_before]
        if not helpers:
            continue
        new_raw = new_blocks[category]
        occurrences = 0

        def add(match):
            nonlocal occurrences
            occurrences += 1
            existing = [item.strip() for item in match.group("body").split(",") if item.strip()]
            merged = [value for value in helpers if value not in existing] + existing
            return match.group("prefix") + " " + ", ".join(merged) + " ]"

        adjusted = pattern.sub(add, new_raw)
        key_count = len(re.findall(r"(?m)^ *allowedAgentPresets:", new_raw))
        if not occurrences or occurrences != key_count:
            raise ValueError("Не удалось сохранить локальные пресеты в списках allowedAgentPresets.")
        if adjusted == new_raw:
            continue
        start = payload.find(new_raw)
        if start < 0 or payload.find(new_raw, start + 1) >= 0:
            raise ValueError("Не удалось однозначно выделить блок пресетов для локальных допусков.")
        replacements.append((start, start + len(new_raw), adjusted))
    for start, end, text in sorted(replacements, reverse=True):
        payload = payload[:start] + text + payload[end:]
    return payload


def _preset_map(document):
    result = {}
    for node in document:
        if not isinstance(node, dict):
            continue
        inserted = node.get("insert")
        if not isinstance(inserted, list):
            continue
        for child in inserted:
            if not isinstance(child, dict):
                continue
            config = child.get("config")
            if isinstance(config, dict) and str(child.get("id", "")).startswith("preset-"):
                result[child["id"]] = child
    return result


def render_template(template, profile):
    resolved = profile.resolve()
    return (template
            .replace("__DSH_PROFILE_URI__", resolved.as_uri())
            .replace("__DSH_PROFILE_PATH__", resolved.as_posix()))


def _updated_patch(original, payload, catalog):
    old_blocks, installed, local_presets = _managed_blocks(original, catalog)
    new_blocks, payload_ids, _ = _managed_blocks(payload, catalog)
    if not old_blocks:
        raise ValueError("В профиле не найдены управляемые пресеты этого репозитория.")
    if set(old_blocks) != set(new_blocks):
        raise ValueError("Состав групп пресетов в архиве не совпадает с установленным профилем.")
    missing = installed - payload_ids
    if missing:
        raise ValueError(
            "В архиве отсутствуют установленные модельные пресеты: "
            + ", ".join(sorted(missing))
        )
    for category, entries in local_presets.items():
        if category in new_blocks:
            new_blocks[category] = _append_local_presets(
                new_blocks[category], [raw for _, raw in entries]
            )
            try:
                yaml.compose(new_blocks[category])
            except yaml.YAMLError as error:
                raise ValueError(
                    "Локальные пресеты несовместимы с новой версией шаблона: "
                    f"{category}: {error}"
                ) from error
    updated = original
    # Replace only the three managed top-level insert nodes. Personal settings,
    # Mnemon, Research Manager, Media Manager and local plugins stay where they are.
    root = yaml.compose(original)
    allowed = {f"preset-{item}" for item in payload_ids} | {MODULE_ID}
    replacements = []
    for node in root.value:
        inserted = _mapping_value(node, "insert")
        if not isinstance(inserted, yaml.SequenceNode):
            continue
        ids = {(_mapping_value(child, "id") or yaml.ScalarNode(tag="", value="")).value for child in inserted.value}
        category = _managed_category(ids, allowed)
        if category:
            replacements.append((_node_start(original, node), _node_end(original, node), new_blocks[category]))
    for start, end, new_text in sorted(replacements, reverse=True):
        updated = updated[:start] + new_text + updated[end:]
    return updated, sorted(payload_ids)


def _validate_patch(before, after, payload):
    loader = update_prompts_yaml_loader()
    old_doc = yaml.load(before, Loader=loader)
    new_doc = yaml.load(after, Loader=loader)
    expected_doc = yaml.load(payload, Loader=loader)
    if not isinstance(new_doc, list) or new_doc is None:
        raise ValueError("Обновлённый патч не является списком верхнего уровня.")
    old_map, new_map, expected_map = _preset_map(old_doc), _preset_map(new_doc), _preset_map(expected_doc)
    if set(new_map) != set(old_map) | set(expected_map):
        raise ValueError("Набор идентификаторов пресетов изменился во время точечной замены.")
    for key, value in expected_map.items():
        if new_map.get(key) != value:
            raise ValueError(f"Пресет {key} не совпал с эталоном архива.")
    for key, value in old_map.items():
        if key not in expected_map and new_map.get(key) != value:
            raise ValueError(f"Локальный пресет изменился при обновлении: {key}")
    if _unmanaged_raw(before, expected_map) != _unmanaged_raw(after, expected_map):
        raise ValueError("Личные и служебные настройки вне управляемых пресетов изменились. Операция остановлена.")
    return new_map


def _unmanaged_raw(text, expected_map):
    root = yaml.compose(text)
    result = []
    for node in root.value:
        inserted = _mapping_value(node, "insert")
        if isinstance(inserted, yaml.SequenceNode):
            ids = {_mapping_value(child, "id").value for child in inserted.value}
            known = set(expected_map)
            preset_group = ids and all(value.startswith("preset-") for value in ids) and ids & known
            if ids == {MODULE_ID} or preset_group:
                continue
        result.append(text[_node_start(text, node):_node_end(text, node)])
    return result


def update_prompts_yaml_loader():
    class Loader(yaml.SafeLoader):
        pass
    Loader.add_multi_constructor("", lambda loader, suffix, node, deep=False: f"<unparsed {suffix}>")
    return Loader



def _known_hashes(repo_root, target):
    known = set()
    repo_root = Path(repo_root)
    relative = "presets/" + target
    revisions = presets.git(repo_root, "log", "--format=%H", "--", relative).decode().splitlines()
    for revision in revisions:
        try:
            known.add(sha256(presets.git(repo_root, "show", f"{revision}:{relative}")))
        except subprocess.CalledProcessError:
            continue
    lock_revisions = presets.git(repo_root, "log", "--format=%H", "--", LOCK_PATH).decode().splitlines()
    for revision in lock_revisions:
        try:
            lock = json.loads(presets.git(repo_root, "show", f"{revision}:{LOCK_PATH}"))
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        known.update(item["sha256"] for item in lock["prompts"] if item["target"] == target)
    return known


def _parsed_preset_maps(before, payload):
    loader = update_prompts_yaml_loader()
    return _preset_map(yaml.load(before, Loader=loader)), _preset_map(yaml.load(payload, Loader=loader))


def analyze(profile, archive, repo_root=None):
    require_yaml()
    repo_root = Path(repo_root or presets.ROOT).resolve()
    profile = Path(profile).resolve(strict=True)
    archive = Path(archive).resolve(strict=True)
    patch_path = profile / "cordis.patch.yml"
    patch_bytes = patch_path.read_bytes()
    bom = patch_bytes.startswith(b"\xef\xbb\xbf")
    had_crlf = b"\r\n" in patch_bytes
    original = patch_bytes.decode("utf-8-sig").replace("\r\n", "\n")
    manifest, template, files = load_archive(archive)
    catalog = [item["id"] for item in manifest["presets"]]
    payload = _preserve_local_access(original, render_template(template, profile), catalog)
    updated, installed = _updated_patch(original, payload, catalog)
    _validate_patch(original, updated, payload)
    current_map, expected_map = _parsed_preset_maps(original, payload)
    if current_map and all(current_map.get(key) == value for key, value in expected_map.items()):
        # DSH 0.3 rewraps long YAML lines on load. Equal settings need no rewrite.
        updated, encoded = original, patch_bytes
    else:
        encoded = (b"\xef\xbb\xbf" if bom else b"") + (updated.replace("\n", "\r\n") if had_crlf else updated).encode("utf-8")

    plan = {
        "schemaVersion": 1,
        "createdAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "profile": str(profile),
        "archive": str(archive),
        "sourceRevision": manifest.get("sourceRevision"),
        "dshVersion": manifest["dshVersion"],
        "presetIds": installed,
        "patch": sha256(patch_bytes),
        "patchAfter": sha256(encoded),
        "patchChanged": encoded != patch_bytes,
        "files": [],
        "unchanged": [],
        "preserved": [],
        "conflicts": [],
        "untouchable": {},
    }

    # Protect every existing runtime module under the local Astra folder,
    # including extra Smart Delegation 2.0 files absent from the archive.
    astra_dir = profile / "local-plugins" / "ptc-astra"
    for path in sorted(astra_dir.rglob("*.mjs")):
        if path.is_file():
            relative = path.relative_to(profile).as_posix()
            plan["untouchable"][relative] = sha256(path.read_bytes())
    for target in LOCAL_OVERRIDES:
        path = profile / target
        if path.is_file():
            plan["untouchable"][target] = sha256(path.read_bytes())

    archive_plugins = {target: data for target, data in files.items() if target.startswith("local-plugins/")}
    known_cache = {}
    for target, new_data in sorted(archive_plugins.items()):
        new_hash = sha256(new_data)
        destination = profile / target
        current_hash = sha256(destination.read_bytes()) if destination.is_file() else None
        if target.startswith(ASTRA_PREFIX) and target.endswith(".mjs"):
            if current_hash == new_hash:
                plan["unchanged"].append(target)
                plan["preserved"].append({"target": target, "reason": "код делегирования сохранён без изменений"})
            elif current_hash is None:
                plan["conflicts"].append({
                    "target": target,
                    "reason": "архив требует новый .mjs в ptc-astra; совместимость с локальным делегированием нужно проверить вручную",
                })
            elif target in LOCAL_OVERRIDES:
                plan["preserved"].append({
                    "target": target,
                    "before": current_hash,
                    "archive": new_hash,
                    "reason": "локальная версия Smart Delegation 2.0 защищена",
                })
            else:
                plan["conflicts"].append({
                    "target": target,
                    "reason": "обновлён общий модуль делегирования относительно установленного; нужна ручная адаптация",
                })
            continue
        if target in LOCAL_OVERRIDES and current_hash is not None:
            plan["preserved"].append({
                "target": target,
                "before": current_hash,
                "archive": new_hash,
                "reason": "локальная редакция сохранена" if current_hash != new_hash else "файл совпадает",
            })
            continue
        if current_hash == new_hash:
            plan["unchanged"].append(target)
        elif current_hash is None:
            plan["files"].append({"target": target, "action": "create", "before": None, "sha256": new_hash})
        else:
            if target not in known_cache:
                known_cache[target] = _known_hashes(repo_root, target)
            if current_hash in known_cache[target]:
                plan["files"].append({"target": target, "action": "update", "before": current_hash, "sha256": new_hash})
            else:
                plan["conflicts"].append({
                    "target": target,
                    "reason": "неизвестная локальная редакция; автоматическая замена остановлена",
                })
    recorded = {item["target"] for item in plan["preserved"]} | set(plan["unchanged"])
    for target, digest in plan["untouchable"].items():
        if target not in recorded:
            plan["preserved"].append({"target": target, "before": digest, "reason": "локальный код делегирования защищён"})

    pending = {item["target"]: archive_plugins[item["target"]] for item in plan["files"]}
    new_patch = encoded if plan["patchChanged"] else None
    plan["ok"] = not plan["conflicts"]
    plan["changed"] = bool(plan["files"] or plan["patchChanged"])
    return plan, new_patch, pending


def apply_update(job, plan, *, check_running=False):
    require_yaml()
    job = Path(job).resolve()
    profile = Path(plan["profile"]).resolve(strict=True)
    patch_path = profile / "cordis.patch.yml"
    original_patch = patch_path.read_bytes()
    if sha256(original_patch) != plan["patch"]:
        raise ValueError("Профиль DSH изменился после подготовки. Запустите проверку снова.")
    if check_running and plan.get("app") and desktop_running(plan["app"]):
        raise ValueError("DSH ещё открыт. Закройте его через меню приложения.")
    for target, digest in plan.get("untouchable", {}).items():
        path = owned_path(profile, target)
        if not path.is_file() or sha256(path.read_bytes()) != digest:
            raise ValueError(f"Локальный модуль делегирования изменился после подготовки: {target}")

    prepared = []
    new_patch = None
    for item in plan["files"]:
        path = owned_path(profile, item["target"])
        new = owned_path(job / "new", item["target"]).read_bytes()
        if sha256(new) != item["sha256"]:
            raise ValueError(f"Повреждён подготовленный файл: {item['target']}")
        old = path.read_bytes() if path.is_file() else None
        if old is None:
            if item["before"] is not None or path.exists():
                raise ValueError(f"Состояние файла изменилось после подготовки: {path}")
        elif sha256(old) != item["before"]:
            raise ValueError(f"Файл изменился после подготовки: {path}")
        prepared.append((path, old, new, item["target"]))
    if plan["patchChanged"]:
        new_patch = (job / "new" / "cordis.patch.yml").read_bytes()
        if sha256(new_patch) != plan["patchAfter"]:
            raise ValueError("Повреждён подготовленный патч профиля.")
        prepared.append((patch_path, original_patch, new_patch, "cordis.patch.yml"))

    backup = job / "backup"
    for _, old, _, target in prepared:
        if old is not None:
            saved = backup / target
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(old)
    applied = []
    write_status = update_prompts.write_status
    write_status(job, "applying", backup=str(backup), sourceRevision=plan.get("sourceRevision"))
    try:
        for path, old, new, target in prepared:
            current = path.read_bytes() if path.is_file() else None
            if current != old:
                raise ValueError(f"Файл изменился во время установки: {path}")
            path.parent.mkdir(parents=True, exist_ok=True)
            update_prompts.atomic_write(path, new)
            applied.append((path, old, new))
        for path, _, new, _ in prepared:
            if path.read_bytes() != new:
                raise ValueError(f"Итоговая сверка не прошла: {path}")
        for target, digest in plan.get("untouchable", {}).items():
            if sha256(owned_path(profile, target).read_bytes()) != digest:
                raise ValueError(f"Код делегирования изменился во время установки: {target}")
    except Exception:
        for path, old, new in reversed(applied):
            if path.is_file() and path.read_bytes() == new:
                if old is None:
                    path.unlink()
                else:
                    update_prompts.atomic_write(path, old)
        raise
    return backup


def owned_path(root, target):
    root = Path(root).resolve()
    if not presets.safe_path(target):
        raise ValueError(f"Недопустимый относительный путь: {target}")
    path = (root / PurePosixPath(target)).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Путь выходит за каталог профиля: {target}")
    return path


def desktop_executable():
    return update_prompts.desktop_executable()


def desktop_running(exe):
    return update_prompts.desktop_running(exe)


def _jobs_root():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise ValueError("LOCALAPPDATA не задан; укажите каталог заданий через jobs_root.")
    return Path(base) / "DSH-PTC-Presets" / "updates"


def queue(profile, archive, *, wait_seconds=24 * 60 * 60, jobs_root=None, repo_root=None, exe=None):
    plan, new_patch, pending = analyze(profile, archive, repo_root)
    if plan["conflicts"]:
        raise ValueError("Есть конфликты; установка не подготовлена.")
    if not plan["changed"]:
        return None
    app = Path(exe) if exe else desktop_executable()
    job = Path(jobs_root or _jobs_root()) / uuid.uuid4().hex
    job.mkdir(parents=True)
    for target, data in pending.items():
        destination = job / "new" / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    if new_patch is not None:
        (job / "new" / "cordis.patch.yml").write_bytes(new_patch)
    plan["app"] = str(app)
    plan["waitSeconds"] = int(wait_seconds)
    (job / "plan.json").write_bytes(presets.encode_json(plan))
    command = subprocess.list2cmdline([sys.executable, "-B", str(Path(__file__).resolve()), "worker", str(job)])
    created = update_prompts.powershell(
        "$ErrorActionPreference = 'Stop'\n"
        "$startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly "
        "-Property @{ShowWindow=[uint16]0}\n"
        "$result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{CommandLine=$env:DSH_PTC_WORKER;ProcessStartupInformation=$startup}\n"
        "if ($result.ReturnValue -ne 0) { throw \"Worker launch failed: $($result.ReturnValue)\" }\n"
        "$result.ProcessId",
        DSH_PTC_WORKER=command,
    )
    if not created.isdigit():
        raise ValueError("Windows не подтвердил запуск процесса обновления.")
    status_path = job / "result.json"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if status_path.is_file():
            status = presets.read_json(status_path)
            if status["status"] == "waiting":
                return job
            if status["status"] in {"applying", "installed"}:
                return job
            raise ValueError(status.get("error", status["status"]))
        time.sleep(0.2)
    raise ValueError("Процесс обновления не подтвердил готовность. Проверьте журнал задания.")


def worker(job):
    import msvcrt
    job = Path(job).resolve()
    plan = presets.read_json(job / "plan.json")
    lock_name = sha256(plan["profile"].casefold().encode("utf-8")) + ".lock"
    with (job.parent / lock_name).open("a+b") as mutex:
        try:
            mutex.seek(0)
            msvcrt.locking(mutex.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            update_prompts.write_status(job, "blocked", error="Для этого профиля уже подготовлено обновление.")
            return
        try:
            update_prompts.write_status(job, "waiting")
            deadline = time.monotonic() + plan.get("waitSeconds", 24 * 60 * 60)
            while desktop_running(plan["app"]):
                if time.monotonic() >= deadline:
                    raise ValueError("DSH оставался открытым дольше отведённого времени. Запустите проверку снова.")
                time.sleep(2)
            backup = apply_update(job, plan)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            update_prompts.write_status(job, "blocked", error=str(error), backup=str(job / "backup"))
            return
        app = Path(plan["app"])
        profile = Path(plan["profile"])
        result = dict(backup=str(backup), sourceRevision=plan.get("sourceRevision"),
                      updated=[item["target"] for item in plan["files"]],
                      patchChanged=plan.get("patchChanged", False))
        update_prompts.write_status(job, "installed", **result, restart="pending")
        environment = dict(os.environ, DSH_HOME=str(profile.parent.parent))
        environment.pop("ELECTRON_RUN_AS_NODE", None)
        try:
            process = subprocess.Popen([str(app)], cwd=app.parent, env=environment,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
            update_prompts.write_status(job, "installed", **result, restart="started", pid=process.pid)
        except OSError as error:
            update_prompts.write_status(job, "installed", **result, restart="failed", error=str(error))


def _print_plan(plan, job=None):
    print(f"Профиль: {plan['profile']}")
    print(f"Архив: {plan['archive']}")
    print(f"DSH: {plan['dshVersion']}; модельных пресетов: {len(plan['presetIds'])}; источник: {plan.get('sourceRevision')}")
    print("Патч профиля: " + ("требует обновления" if plan["patchChanged"] else "актуален"))
    print(f"Файлов к обновлению: {len(plan['files'])}; без изменений: {len(plan['unchanged'])}; защищено записей: {len(plan['preserved'])}")
    for item in plan["files"]:
        print(f"  {item['action']}: {item['target']}")
    for item in plan["preserved"]:
        print(f"  сохраняется: {item['target']} — {item['reason']}")
    for item in plan["conflicts"]:
        print(f"  КОНФЛИКТ: {item['target']} — {item['reason']}")
    if job is not None:
        print(f"Задание: {job}; отчёт: {job / 'result.json'}")
    elif not plan["conflicts"] and not plan["changed"]:
        print("Обновление не требуется.")
    elif not plan["conflicts"]:
        print("Изменения готовы к безопасной установке.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for name in ("check", "queue"):
        command = modes.add_parser(name)
        command.add_argument("--profile-dir", type=Path, default=(
            Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh") / "profiles" / "desktop"
        ))
        command.add_argument("--archive", type=Path, required=True)
        if name == "queue":
            command.add_argument("--wait-hours", type=float, default=24)
            command.add_argument("--jobs-root", type=Path)
    modes.add_parser("worker", help=argparse.SUPPRESS).add_argument("job", type=Path)
    args = parser.parse_args()
    if args.mode == "worker":
        worker(args.job.resolve())
        return 0
    if args.mode == "check":
        plan, _, _ = analyze(args.profile_dir, args.archive)
        _print_plan(plan)
        return 0 if plan["ok"] else 2
    plan, _, _ = analyze(args.profile_dir, args.archive)
    if plan["conflicts"]:
        _print_plan(plan)
        return 2
    if not plan["changed"]:
        _print_plan(plan)
        return 0
    job = queue(args.profile_dir, args.archive, wait_seconds=max(1, round(args.wait_hours * 3600)),
                jobs_root=args.jobs_root)
    _print_plan(plan, job)
    print("Обновление подготовлено. Полностью выйдите из DSH через меню приложения; worker применит его и запустит DSH снова.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError, BadZipFile) as error:
        raise SystemExit(f"Обновление профиля остановлено: {error}")