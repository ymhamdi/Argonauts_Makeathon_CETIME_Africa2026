"""Fixtures for the gateway tests (helpers live in gwfakes.py)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from argogw.config import Settings  # noqa: E402
from argosec.siteconfig import CONTRACT_DIR  # noqa: E402
from gwfakes import Devices  # noqa: E402


@pytest.fixture
def devices(tmp_path):
    return Devices(tmp_path)


@pytest.fixture
def settings(tmp_path, devices):
    return Settings(site_path=CONTRACT_DIR / "site.example.json", devices_path=devices.path,
                    db_path=tmp_path / "gw.db", period_s=60, dev=True, close_grace_s=5)
