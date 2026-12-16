"""Create the isolated local Codeskys database and temporary inspection accounts."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kova import create_app
from kova.db import connect, migrate
from kova.users import create_user


ACCOUNTS = (
    ("admin.local@codeskys.dev", "Local Administrator", "CodeskysLocalAdmin!2026", "admin"),
    ("candidate.local@codeskys.dev", "Local Candidate", "CodeskysLocalStudent!2026", "student"),
)


def main() -> int:
    app = create_app()
    path = Path(app.config["DATABASE"])
    version = migrate(path)
    db = connect(path)
    try:
        for email, name, password, role in ACCOUNTS:
            row = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if row is None:
                create_user(db, email, name, password, role)
                state = "created"
            else:
                state = "already exists"
            print(f"{role}: {email} ({state})")
            print(f"  password: {password}")
    finally:
        db.close()
    print(f"database: {path}")
    print(f"schema: {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
