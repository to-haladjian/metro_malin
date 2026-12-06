import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def sample_payload() -> dict:
    return load_fixture("disruptions_sample.json")


@pytest.fixture(autouse=True)
def no_tracking(monkeypatch):
    """Tests never write to the project's MLflow database; tracking tests switch it back on."""
    monkeypatch.setenv("METRO_MALIN_TRACKING", "off")


@pytest.fixture
def engine():
    """In-memory SQLite shared across sessions (StaticPool), standing in for Supabase."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    yield engine
    engine.dispose()
