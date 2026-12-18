"""
Pytest session isolation configuration for SAINGAN NOLIMIT.

Ensures bare `pytest` never wipes or mutates the live `social_intelligence.db`:
- `pytest_configure` redirects `DATABASE_URL` to a temporary SQLite file and forces
  `DB_BACKEND="sqlite"` before test modules import `src.database.connection`.
- `collect_ignore` skips `test_tahap1_ingestion.py` per R6 Zero-Dummy Policy: it is an
  obsolete Phase-1 stub test that launches live headless browsers against nonexistent
  accounts and expects pre-Zero-Dummy fabricated `posts_added` counts on Shopee.
"""

import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

# Ensure project root is on sys.path
_BASE_DIR = Path(__file__).resolve().parent.parent
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

# R6 Zero-Dummy Policy: exclude obsolete Phase-1 stub browser test from bare pytest runs.
collect_ignore = ["test_tahap1_ingestion.py"]

_PYTEST_TMPDIR: Optional[tempfile.TemporaryDirectory] = None


def pytest_configure(config):
    """Redirect DATABASE_URL to an isolated temporary SQLite file before test imports."""
    global _PYTEST_TMPDIR
    _PYTEST_TMPDIR = tempfile.TemporaryDirectory(prefix="saingan_nolimit_pytest_")
    temp_db_path = Path(_PYTEST_TMPDIR.name) / "pytest_isolated.db"
    os.environ["DB_BACKEND"] = "sqlite"
    os.environ["DATABASE_URL"] = f"sqlite:///{temp_db_path}"
    setattr(config, "_saingan_nolimit_tmpdir", _PYTEST_TMPDIR)


def pytest_unconfigure(config):
    """Clean up the temporary SQLite directory after pytest completes."""
    global _PYTEST_TMPDIR
    tmpdir = getattr(config, "_saingan_nolimit_tmpdir", None) or _PYTEST_TMPDIR
    if tmpdir is not None:
        try:
            tmpdir.cleanup()
        except Exception:
            pass
    _PYTEST_TMPDIR = None
