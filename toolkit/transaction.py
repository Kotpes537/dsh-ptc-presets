"""Profile-scoped history with a durable before-image prior to each write."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile

STATE = ".netkach-state.json"


def path_for(profile, name):
    if name not in (STATE, "cordis.patch.yml") and not re.fullmatch(
        r"local-plugins/(?:ptc-astra|ptc-workflow|research-manager)/(?:[\w-]+/)*[\w.-]+\.(?:mjs|md)", name):
        raise ValueError(f"Недопустимый путь {name}")
    p = profile / name
    for entry in [p, *p.parents]:
        if entry.exists() or entry.is_symlink():
            info = entry.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                raise ValueError(f"Ссылка или точка повторного анализа: {entry}")
        if entry == profile:
            break
    return p


def read(path):
    return path.read_bytes() if path.exists() else None


def digest(content):
    return hashlib.sha256(content).hexdigest() if content is not None else None


def write(path, content):
    if content is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def history(profile, recovered=None):
    if not profile.is_dir() or profile.resolve() != profile.absolute():
        raise ValueError("Выберите существующий профиль без перенаправления.")
    directory = profile / ".netkach-backups"
    directory.mkdir(mode=0o700, exist_ok=True)
    # Check all history paths, including sqlite sidecars, before opening.
    for p in (directory, *directory.glob("*")):
        if p.is_symlink() or getattr(p.lstat(), "st_file_attributes", 0) & 1024:
            raise ValueError("Резервное хранилище содержит ссылку.")
    lock = (directory / "lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = sqlite3.connect(directory / "history.sqlite")
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, status TEXT);
                CREATE TABLE IF NOT EXISTS files(run INTEGER, name TEXT, before BLOB, after TEXT,
                                                   PRIMARY KEY(run,name));
            """)
            pending = db.execute("SELECT id FROM runs WHERE status='pending'").fetchall()
            for (run,) in pending:
                restore(profile, db, run)
                if recovered is not None:
                    recovered.append(run)
            yield db
        finally:
            db.close()
    finally:
        lock.close()


def restore(profile, db, run):
    rows = db.execute("SELECT name,before,after FROM files WHERE run=? ORDER BY name DESC", (run,)).fetchall()
    for name, before, after in rows:
        current = read(path_for(profile, name))
        if current != before and digest(current) != after:
            raise ValueError(f"Файл изменён после установки: {name}. Откат остановлен.")
    with db:
        db.execute("UPDATE runs SET status='pending' WHERE id=?", (run,))
    for name, before, after in rows:
        path = path_for(profile, name)
        current = read(path)
        if current == before:
            continue
        if digest(current) != after:
            raise ValueError(f"Конфликт при восстановлении {name}")
        write(path, before)
    with db:
        db.execute("UPDATE runs SET status='restored' WHERE id=?", (run,))


def rollback(profile):
    recovered = []
    with history(profile, recovered) as db:
        if recovered:
            return f"Восстановлена прерванная операция № {recovered[-1]}."
        row = db.execute("SELECT MAX(id) FROM runs WHERE status='done'").fetchone()
        if not row[0]:
            return "Нет установки для отката."
        restore(profile, db, row[0])
        return f"Восстановлена копия № {row[0]}."


def install(profile, catalog, choices, validate, after_write=None, *, mnemon=False, verify=None):
    validate()
    with history(profile) as db:
        previous_state = read(path_for(profile, STATE))
        old = json.loads(previous_state or b"{}")
        patch = read(path_for(profile, "cordis.patch.yml"))
        original = patch or b""
        if mnemon:
            from mnemon import configure
            original = configure(profile, original)
        if choices or not mnemon:
            settings, files = catalog.plan(profile, choices, old, original)
        else:
            settings, files = dict(old), {"cordis.patch.yml": original}
        owned = dict(old.get("hashes", {}))
        changes = {}
        for name, content in files.items():
            current = read(path_for(profile, name))
            if name == "cordis.patch.yml":
                if current != patch:
                    raise ValueError("Профиль изменён во время подготовки.")
            elif name in owned:
                if owned[name] != digest(current):
                    raise ValueError(f"Локальные изменения в {name}")
            elif current is not None and current != content:
                raise ValueError(f"Уже существует другой файл {name}")
            if current != content:
                changes[name] = current, content
            if name != "cordis.patch.yml":
                owned[name] = digest(content)
        settings["hashes"] = owned
        state = json.dumps(settings, ensure_ascii=False, sort_keys=True).encode()
        if state != previous_state:
            changes[STATE] = previous_state, state
        if not changes:
            return "Выбранные компоненты уже установлены."
        if verify:
            verify(files["cordis.patch.yml"])
        with db:
            run = db.execute("INSERT INTO runs(status) VALUES('pending')").lastrowid
            db.executemany("INSERT INTO files VALUES(?,?,?,?)",
                           [(run,n,b,digest(a)) for n,(b,a) in changes.items()])
        try:
            for name, (before, after) in changes.items():
                path = path_for(profile, name)
                if read(path) != before:
                    raise ValueError(f"Параллельное изменение {name}")
                write(path, after)
                if after_write:
                    after_write(name)
            with db:
                db.execute("UPDATE runs SET status='done' WHERE id=?", (run,))
        except Exception:
            restore(profile, db, run)
            raise
        return f"Установка завершена. Резервная копия № {run}."
