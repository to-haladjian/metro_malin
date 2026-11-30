import importlib.util
from pathlib import Path

import pytest

from metro_malin.config import MissingSettingError, require_env

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def no_dotenv(monkeypatch):
    """Ignore the developer's real .env so tests only see what they set."""
    monkeypatch.setattr("metro_malin.config.load_dotenv", lambda: None)


def test_require_env_explains_missing_setting(no_dotenv, monkeypatch):
    monkeypatch.delenv("PRIM_API_KEY", raising=False)
    with pytest.raises(MissingSettingError, match="PRIM_API_KEY"):
        require_env("PRIM_API_KEY")


def test_collect_script_exits_2_without_config(no_dotenv, monkeypatch):
    monkeypatch.delenv("PRIM_API_KEY", raising=False)
    assert load_script("collect_disruptions").main() == 2


def test_collect_script_exits_2_on_placeholder_brackets(no_dotenv, monkeypatch):
    monkeypatch.setenv("PRIM_API_KEY", "k")
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres.ref:[secret]@host:5432/postgres")
    assert load_script("collect_disruptions").main() == 2


def test_trim_payload_keeps_metro_first_and_only_referenced_lines(sample_payload):
    trimmed = load_script("capture_sample").trim_payload(sample_payload, keep=1)
    assert [d["id"] for d in trimmed["disruptions"]] == ["d-metro-13-interruption"]
    assert [line["shortName"] for line in trimmed["lines"]] == ["13"]
    assert trimmed["lastUpdatedDate"] == sample_payload["lastUpdatedDate"]
