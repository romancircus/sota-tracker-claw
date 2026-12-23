"""Isolate mutable repository data files during pytest runs."""

import shutil
from pathlib import Path

import pytest


REPO_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(autouse=True)
def _isolate_mutable_data_files(tmp_path_factory, monkeypatch):
    """Copy tracked hardware profiles and SQLite DB into a separate temp dir per test."""
    isolated_data = tmp_path_factory.mktemp("sota-data")

    src_profiles = REPO_DATA_DIR / "hardware_profiles.json"
    dst_profiles = isolated_data / "hardware_profiles.json"
    if src_profiles.is_file():
        shutil.copy2(src_profiles, dst_profiles)

    src_db = REPO_DATA_DIR / "sota.db"
    dst_db = isolated_data / "sota.db"
    if src_db.is_file():
        shutil.copy2(src_db, dst_db)

    import utils.hardware as hardware_mod

    monkeypatch.setattr(hardware_mod, "DATA_DIR", isolated_data)
    monkeypatch.setattr(hardware_mod, "HARDWARE_PROFILES_PATH", dst_profiles)

    try:
        import server as server_mod

        monkeypatch.setattr(server_mod, "DB_PATH", dst_db)
    except Exception:
        pass
