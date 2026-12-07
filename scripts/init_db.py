#!/usr/bin/env python3
"""Create / upgrade the SQLite database (safe to run repeatedly)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import config, core  # noqa: E402

config.load_env()
core.init_db()
print("Database ready:", config.db_path())
