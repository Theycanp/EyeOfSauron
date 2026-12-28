"""List, and with ``--apply`` remove, old database copies that releases left behind.

Every release and rollback keeps a full copy of the database (about half a
gigabyte) and nothing ever removed one. The rule, applied to each kind of copy
separately: the newest five stay, and so does everything younger than 14 days.
Daily backups look after themselves and are not touched.

Without ``--apply`` nothing is changed. The release lock is held throughout, so
this never runs while a release is being installed or rolled back.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import re
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

KEEP_NEWEST = 5
KEEP_DAYS = 14
_NAME = re.compile(r"(?P<kind>pre-release|pre-rollback|failed-release|failed-rollback|displaced-rollback)"
                   r"-[A-Za-z0-9][A-Za-z0-9._-]*-(?P<stamp>\d{8}T\d{6}Z)\Z")


def removable(root: Path, now: float, *, keep_newest: int = KEEP_NEWEST, keep_days: int = KEEP_DAYS) -> list[Path]:
    """Copies outside the rule, oldest first. The age comes from the name: a copy of files keeps no useful date."""
    kinds: dict[str, list[tuple[float, Path]]] = {}
    for path in root.iterdir():
        match = _NAME.fullmatch(path.name)
        if match is None or path.is_symlink() or not path.is_dir():
            continue
        made = datetime.strptime(match["stamp"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).timestamp()
        kinds.setdefault(match["kind"], []).append((made, path))
    found = [item for copies in kinds.values() for item in sorted(copies, reverse=True)[keep_newest:]
             if now - item[0] >= keep_days * 86400]
    return [path for _, path in sorted(found)]


def _size(path: Path) -> int:
    return sum(item.lstat().st_size for item in path.rglob("*") if not item.is_dir())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path("/var/backups/eyeofsauron"))
    parser.add_argument("--release-lock", type=Path, default=Path("/opt/eyeofsauron/.release.lock"))
    parser.add_argument("--apply", action="store_true", help="remove the listed copies; without it they are only listed")
    args = parser.parse_args(argv)
    try:
        if args.root.name != "eyeofsauron" or any(path.is_symlink() for path in (args.root, *args.root.parents)):
            raise ValueError("backup root must be an eyeofsauron directory without symbolic links")
        descriptor = os.open(args.release_lock, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            total = 0
            for path in removable(args.root, time.time()):
                size = _size(path)
                total += size
                if args.apply:
                    shutil.rmtree(path)
                print(f"{'removed' if args.apply else 'would remove'} {path} ({size // 2**20} MB)")
            print(f"{total // 2**20} MB {'freed' if args.apply else 'could be freed; add --apply to remove'}")
        finally:
            os.close(descriptor)
    except BlockingIOError:
        print("a release is being installed; nothing was removed", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"backups were not pruned: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
