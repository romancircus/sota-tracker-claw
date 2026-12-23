"""Isolate mutable repository data files during pytest runs."""

import shutil
from pathlib import Path

import pytest


REPO_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(autouse=True)
def _isolate_mutable_data_files(tmp_path_factory, monkeypatch):
    """Copy tracked hardware profiles and SQLite DB into a separate temp dir per test."""
    isolated_data = tmp_path_factory.mktemp("sota-data")

    for filename in ("hardware_profiles.json", "sota.db", "forbidden.json", "vram_estimates.json"):
        src = REPO_DATA_DIR / filename
        if src.is_file():
            shutil.copy2(src, isolated_data / filename)

    dst_profiles = isolated_data / "hardware_profiles.json"
    dst_vram = isolated_data / "vram_estimates.json"
    dst_db = isolated_data / "sota.db"
    dst_forbidden = isolated_data / "forbidden.json"

    import utils.hardware as hardware_mod

    monkeypatch.setattr(hardware_mod, "DATA_DIR", isolated_data)
    monkeypatch.setattr(hardware_mod, "HARDWARE_PROFILES_PATH", dst_profiles)
    monkeypatch.setattr(hardware_mod, "VRAM_ESTIMATES_PATH", dst_vram)

    try:
        import server as server_mod

        monkeypatch.setattr(server_mod, "DATA_DIR", isolated_data)
        monkeypatch.setattr(server_mod, "DB_PATH", dst_db)
        monkeypatch.setattr(server_mod, "FORBIDDEN_PATH", dst_forbidden)
    except ImportError:
        pass
