#!/usr/bin/env python3
"""Create an administrator, or give one back full access with a new password.

The password is asked for or read from a file, never taken from the command line.
"""

from __future__ import annotations

import argparse
import getpass
import time
from pathlib import Path

from argus.auth import AdminAuth
from argus.database import Database


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap an EyeOfSauron admin user")
    parser.add_argument("username")
    parser.add_argument("--display-name", default="Administrator")
    parser.add_argument("--database", type=Path, default=Path("/var/lib/argus/state.db"))
    parser.add_argument("--password-file", type=Path)
    parser.add_argument("--create-database", action="store_true", help="start a new, empty database at that path")
    args = parser.parse_args(argv)
    if not args.database.is_file() and not args.create_database:
        # Opening a mistyped path would create a database and report success.
        parser.error(f"there is no database at {args.database}")
    password = (
        args.password_file.read_text(encoding="utf-8").rstrip("\r\n")
        if args.password_file
        else getpass.getpass("New password: ")
    )
    database = Database(args.database)
    try:
        auth = AdminAuth(database)
        username = auth.validate_username(args.username)
        existing = database.get_admin_user_for_auth(username)
        now = int(time.time())
        encoded = auth.hash_password(password)
        if existing is None:
            database.create_admin_user(
                username, args.display_name, encoded, "admin", "local-bootstrap", now
            )
            print(f"created administrator: {username}")
        else:
            database.set_admin_user_password(
                int(existing["id"]), encoded, "local-bootstrap", now
            )
            # Who runs this has lost access: a disabled or demoted account
            # would still be locked out with the new password.
            database.update_admin_user(
                int(existing["id"]), str(existing["display_name"]), "admin", True, "local-bootstrap", now
            )
            print(f"reset password of enabled administrator: {username}")
    finally:
        database.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
