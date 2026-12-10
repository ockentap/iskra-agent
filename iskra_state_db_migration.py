"""Startup migration of the legacy Hermes state-database filename to Iskra.

The profile store keeps its current, brand-neutral name ``state.db``.  Two
older names exist in the field:

* ``hermes_state.db`` — the pre-rename Hermes filename.  Whenever a profile
  home still carries it, it is renamed to :data:`RENAMED_DB_NAME`
  (``iskra_state.db``) at startup, with every SQLite sidecar (``-wal``,
  ``-shm``, ``-journal``) moved in the same operation.
* ``iskra_state.db`` — the fork's compatibility name.  It is used when the
  profile has no ``state.db`` yet, so a migrated pre-rename profile opens its
  data under the new name without a copy step.

The rename is not atomic across several files, so an intent journal records
the move before the first rename and every startup finishes an interrupted
migration before the store is opened.  A per-home advisory lock serialises two
processes, and a live holder of the legacy database (a running gateway) stops
the migration until that process exits rather than renaming an open inode.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

logger = logging.getLogger(__name__)

CURRENT_DB_NAME = "state.db"
LEGACY_DB_NAME = "hermes_state.db"          # shape:keep-legacy
RENAMED_DB_NAME = "iskra_state.db"
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
JOURNAL_NAME = ".iskra-state-db.migration.json"
LOCK_NAME = ".iskra-state-db.migration.lock"
LOCK_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class MigrationResult:
    """What one :func:`migrate_state_db` call did."""

    status: str          # "none" | "renamed" | "recovered" | "kept-new" | "symlinked" | "held" | "locked"
    detail: str = ""

    @property
    def migrated(self) -> bool:
        return self.status in ("renamed", "recovered")


def _journal_path(home: Path) -> Path:
    return home / JOURNAL_NAME


def _lock_path(home: Path) -> Path:
    return home / LOCK_NAME


def _fsync_dir(path: Path) -> None:
    """Make a rename durable; best effort on platforms that refuse directory fsync."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


@contextmanager
def _home_lock(home: Path, timeout: float = LOCK_TIMEOUT_S) -> Iterator[bool]:
    """Advisory exclusive lock serialising migrations of one profile home.

    Yields ``False`` when the lock could not be taken in *timeout* seconds; the
    caller leaves the files for the next startup instead of blocking opening
    the store.
    """
    lock = _lock_path(home)
    try:
        handle = open(lock, "a+b")
    except OSError:
        yield False
        return
    try:
        acquired = False
        if os.name == "nt":  # pragma: no cover - Windows-only branch
            import msvcrt
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    time.sleep(0.1)
        else:
            import fcntl
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        break
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.1)
        yield acquired
    finally:
        try:
            if os.name != "nt":
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def _write_journal(home: Path, src: Path, dst: Path) -> None:
    payload = {"version": 1, "source": src.name, "target": dst.name,
               "sidecars": list(SIDECAR_SUFFIXES)}
    tmp = _journal_path(home).with_name(JOURNAL_NAME + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, _journal_path(home))
    _fsync_dir(home)


def _clear_journal(home: Path) -> None:
    try:
        _journal_path(home).unlink()
    except FileNotFoundError:
        return
    _fsync_dir(home)


def _read_journal(home: Path) -> Optional[dict]:
    try:
        return json.loads(_journal_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _move_sidecars(src: Path, dst: Path) -> None:
    """Rename every sidecar that still sits on the legacy name."""
    for suffix in SIDECAR_SUFFIXES:
        old = Path(str(src) + suffix)
        new = Path(str(dst) + suffix)
        if new.exists() or not old.exists():
            continue
        try:
            os.replace(old, new)
        except OSError as exc:
            logger.warning("state db migration: could not move %s -> %s: %s", old.name, new.name, exc)


def _finish(src: Path, dst: Path) -> str:
    """Complete a recorded migration; returns a status word."""
    if dst.exists():
        # The new name won.  A sidecar the old name still owns is stale and
        # must not be attached to the new database by a future open.
        _move_sidecars(src, dst)
        if src.exists() and not dst.is_symlink():
            logger.warning("state db migration: both %s and %s exist; keeping %s",
                           src.name, dst.name, dst.name)
        return "kept-new"
    _move_sidecars(src, dst)
    if not src.exists():
        return "recovered"
    os.replace(src, dst)
    _fsync_dir(dst.parent)
    return "recovered"


def _holders_of(path: Path) -> list[tuple[int, str]]:
    """Other processes holding *path* (or a sidecar), or [] when unknown."""
    try:
        from persistence.sqlite._state.holders import foreign_state_db_holders
        return loose_holders(foreign_state_db_holders(path))
    except Exception:  # health: allow BLE001 -- holder probing is advisory
        return []


def loose_holders(holders):
    return [h for h in holders if h and h[0] != os.getpid()]


def migrate_state_db(home: str | Path, *, timeout: float = LOCK_TIMEOUT_S) -> MigrationResult:
    """Migrate *home*'s legacy state database to the Iskra compatibility name.

    Idempotent and safe to call on every profile open.  Returns a
    :class:`MigrationResult` describing the action; never raises for ordinary
    filesystem contention (a later call retries).
    """
    home = Path(home)
    try:
        if not home.is_dir():
            return MigrationResult("none", "profile home does not exist")
    except OSError:
        return MigrationResult("none", "unreadable profile home")

    src = home / LEGACY_DB_NAME
    dst = home / RENAMED_DB_NAME
    journal = _read_journal(home)

    if not journal and not src.exists():
        return MigrationResult("none")
    if not journal:
        # Both names present: the new one wins; leave the old file as a forensic
        # copy but never open it as the live store.
        if dst.exists():
            logger.warning("state db migration: both %s and %s exist; keeping %s",
                           src.name, dst.name, dst.name)
            return MigrationResult("kept-new", f"{src.name} kept beside {dst.name}")
        if src.is_symlink():
            return _adopt_symlink(src, dst)
        if src.exists() and _holders_of(src):
            return MigrationResult("held", f"{src.name} is held by another process")

    with _home_lock(home, timeout) as acquired:
        if not acquired:
            return MigrationResult("locked", "migration lock busy")
        # Re-read under the lock: another process may have completed the move.
        journal = _read_journal(home)
        if journal:
            outcome = _finish(src, dst)
            _clear_journal(home)
            logger.info("state db migration: recovered interrupted migration (%s)", outcome)
            return MigrationResult("recovered", outcome)
        if not src.exists():
            return MigrationResult("none")
        if dst.exists():
            return MigrationResult("kept-new", f"{src.name} kept beside {dst.name}")
        if src.is_symlink():
            return _adopt_symlink(src, dst)
        if _holders_of(src):
            return MigrationResult("held", f"{src.name} is held by another process")
        _write_journal(home, src, dst)
        try:
            _move_sidecars(src, dst)
            os.replace(src, dst)
            _fsync_dir(home)
        except OSError as exc:
            # The journal stays behind: the next call finishes the job.
            logger.warning("state db migration: %s -> %s failed: %s", src.name, dst.name, exc)
            return MigrationResult("none", f"rename failed: {exc}")
        _clear_journal(home)
        logger.info("state db migration: renamed %s -> %s", src.name, dst.name)
        return MigrationResult("renamed")


def _adopt_symlink(src: Path, dst: Path) -> MigrationResult:
    """Make *dst* a symlink to the same target, leaving the legacy link alone."""
    try:
        target = os.readlink(src)
    except OSError as exc:
        return MigrationResult("none", f"unreadable legacy symlink: {exc}")
    if dst.exists() or dst.is_symlink():
        return MigrationResult("kept-new")
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        os.symlink(target, tmp)
        os.replace(tmp, dst)
        _fsync_dir(dst.parent)
    except OSError as exc:
        return MigrationResult("none", f"symlink failed: {exc}")
    logger.info("state db migration: %s was a symlink; linked %s to its target", src.name, dst.name)
    return MigrationResult("symlinked", target)


def resolve_state_db_path(home: str | Path, *, migrate: bool = True) -> Path:
    """The state database file *home* opens: current name, else Iskra compat name.

    ``state.db`` is the present store and always wins when it exists.
    ``iskra_state.db`` is opened only when the current name is absent, which is
    how a profile migrated off ``hermes_state.db`` keeps its data.
    """
    home = Path(home)
    if migrate:
        migrate_state_db(home)
    current = home / CURRENT_DB_NAME
    if current.exists():
        return current
    renamed = home / RENAMED_DB_NAME
    if renamed.exists():
        return renamed
    # Migration was deferred because another process holds the legacy file (or
    # the advisory lock was busy); keep reading the data under the old name
    # until the next open can complete the rename.
    legacy = home / LEGACY_DB_NAME
    if legacy.exists():
        return legacy
    return current


__all__ = [
    "CURRENT_DB_NAME",
    "JOURNAL_NAME",
    "LEGACY_DB_NAME",
    "LOCK_NAME",
    "RENAMED_DB_NAME",
    "MigrationResult",
    "migrate_state_db",
    "resolve_state_db_path",
]
