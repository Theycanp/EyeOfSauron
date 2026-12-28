from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from argus import __version__
from argus.backup import BackupError, create_backup, verify_backup


BUNDLE_NAME = re.compile(r"daily-\d{8}T\d{6}Z-[0-9a-f]{8}\Z")
UNFINISHED_NAME = re.compile(r"\.daily-\d{8}T\d{6}Z-[0-9a-f]{8}\.tmp-[A-Za-z0-9_]+\Z")
STATUS_FILENAME = "backup-status.json"


def _own_directories(root: Path, name: re.Pattern[str]) -> list[Path]:
    return sorted(path for path in root.iterdir() if name.fullmatch(path.name) and not path.is_symlink() and path.is_dir()
                  and path.stat().st_uid == os.geteuid())


def write_status(database: Path, bundle: Path, verified_at: int, damaged: str | None) -> None:
    """Tell the engine when the last good backup was made; it warns the owner when that is too long ago.

    The backup runs as root and the engine does not, so the file is readable by
    all. The directory lets nobody but the engine in, and there is no secret in it.
    """
    target = database.resolve().parent / STATUS_FILENAME
    size = sum(path.stat().st_size for path in bundle.iterdir() if path.is_file())
    descriptor, name = tempfile.mkstemp(prefix=f".{STATUS_FILENAME}.", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"verified_at": verified_at, "path": str(bundle), "bytes": size, "damaged": damaged}, handle)
            handle.write("\n")
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def daily_backup(database: Path, root: Path, managed_config: Path | None, keep: int = 14, *,
                 configuration: Path | None = None) -> Path:
    """Make and verify today's bundle, remove those beyond ``keep`` and look at an older one again."""
    if not 1 <= keep <= 365:
        raise ValueError("daily backup retention must be between 1 and 365")
    if not root.is_absolute() or root.name != "daily" or root.parent.name != "eyeofsauron":
        raise ValueError("backup root must be an absolute eyeofsauron/daily directory")
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise ValueError("backup root cannot contain symbolic links")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_uid != os.geteuid():
        raise ValueError("backup root must be owned by the backup process user")
    root.chmod(0o700)
    descriptor = os.open(root / ".backup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Whoever holds the lock is the only one writing, so these were interrupted.
        for unfinished in _own_directories(root, UNFINISHED_NAME):
            shutil.rmtree(unfinished)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        output = root / f"daily-{stamp}-{uuid.uuid4().hex[:8]}"
        create_backup(
            database, output, managed_config=managed_config, configuration=configuration,
            source_revision=f"scheduled:{__version__}",
        )
        verify_backup(output)
        verified_at = int(time.time())
        # Every bundle was verified when it was made. Reading all of them again
        # each day took longer the more there were, until nothing was pruned.
        older = [path for path in reversed(_own_directories(root, BUNDLE_NAME)) if path != output]
        for path in older[max(0, keep - 1):]:
            shutil.rmtree(path)
        kept = older[:max(0, keep - 1)]
        damaged = None
        if kept:
            # The one in the middle: as the days pass each bundle comes by once.
            checked = kept[len(kept) // 2]
            try:
                verify_backup(checked)
            except (BackupError, OSError, ValueError, KeyError, TypeError) as exc:
                damaged = checked.name
                print(f"older backup is damaged: {checked.name}: {exc}", file=sys.stderr)
        write_status(database, output, verified_at, damaged)
        return output
    finally:
        os.close(descriptor)


def main() -> int:
    parser = argparse.ArgumentParser(description="Create and retain verified daily Argus backups")
    parser.add_argument("--database", type=Path, default=Path("/var/lib/argus/state.db"))
    parser.add_argument("--root", type=Path, default=Path("/var/backups/eyeofsauron/daily"))
    parser.add_argument("--managed-config", type=Path, default=Path("/var/lib/argus/managed-sources.json"))
    parser.add_argument("--configuration", type=Path, default=Path("/etc/argus/config.toml"))
    parser.add_argument("--keep", type=int, default=14)
    parser.add_argument("--release-lock", type=Path, default=Path("/opt/eyeofsauron/.release.lock"))
    args = parser.parse_args()
    try:
        descriptor = os.open(args.release_lock, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            output = daily_backup(args.database, args.root, args.managed_config, args.keep, configuration=args.configuration)
        finally:
            os.close(descriptor)
    except (BackupError, OSError, ValueError) as exc:
        print(f"daily backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"verified daily backup: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
