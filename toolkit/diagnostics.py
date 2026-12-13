"""Validate the completed DSH profile import before committing a transaction."""
import re
import subprocess


class ImportFailure(RuntimeError):
    """The caller must restore the transaction backup."""


def check_import(result: subprocess.CompletedProcess[str]) -> None:
    """Inspect captured stdout and stderr from a text-mode DSH invocation."""
    for stream in (result.stdout, result.stderr):
        if stream is None:
            raise ImportFailure("Не удалось прочитать журнал импорта DSH.")
        plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", stream)
        if re.search(r"\bskipping\s+profile\s+bundle\b", plain, re.IGNORECASE):
            raise ImportFailure("DSH пропустил пакет профиля. Установка прервана.")
    if result.returncode:
        raise ImportFailure(f"DSH завершил импорт с кодом {result.returncode}.")


def probe(executable):
    """Accept only the version explicitly supported by this payload."""
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory
    executable = Path(executable)
    if not executable.is_absolute() or not executable.is_file():
        raise ValueError("Выберите исполняемый файл DSH CLI.")
    with TemporaryDirectory() as scratch:
        result = subprocess.run([str(executable), "--version"], cwd=scratch,
                                env={**os.environ, "DSH_HOME": scratch},
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=10, check=False)
    check_import(result)
    if result.stderr.strip():
        raise ValueError("DSH сообщил предупреждение при проверке версии. Установка остановлена.")
    if not re.fullmatch(r"(?:dsh(?: cli)?\s+)?v?0\.2\.2-rc\.5", result.stdout.strip(), re.I):
        raise ValueError("Версия DSH не подтверждена. Поддерживается только 0.2.2-rc.5.")
    return "DSH 0.2.2-rc.5"


def check_profile(profile):
    """Recognize explicit incompatible Files packages in a profile's node_modules."""
    import json
    for directory in (profile / "node_modules", profile / "local-plugins/node_modules"):
        for path in [directory / "dsh-files/package.json", directory / "@deepseek-ai/dsh-files/package.json"]:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("version") == "0.7.0":
                    raise ValueError("Обнаружен несовместимый DSH Files 0.7.0.")


def default_cli():
    import os
    from pathlib import Path
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    for root in (base, Path.home() / "AppData/Local"):
        cli = root / "Programs/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd"
        if cli.is_file():
            return str(cli)
    return ""


def verify_patch(executable, payload):
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as tmp:
        patch = Path(tmp) / "netkach.patch.yml"
        patch.write_bytes(payload)
        result = subprocess.run([str(executable), "--profile", "web", "--patch", str(patch), "--dump-config"],
                                cwd=tmp, env={**os.environ, "DSH_HOME":tmp},
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=60, check=False)
        check_import(result)
        if not result.stdout.strip():
            raise ValueError("DSH не вернул состав проверочного профиля.")
