import json

import pytest

from metro_malin import serving
from metro_malin.serving import FORECAST, MANIFEST, REQUIRED, build_bundle, data_dir


def fill(directory, names):
    for name in names:
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 10)


def test_bundle_copies_tables_and_writes_a_manifest(tmp_path):
    source, target = tmp_path / "processed", tmp_path / "serving"
    fill(source, REQUIRED + FORECAST[:-1])
    (source / "forecast_model").mkdir()
    (source / "forecast_model" / "metadata.json").write_text(json.dumps(
        {"cutoff": "2026-06-30", "forecast_period": ["2026-07-01", "2027-06-30"], "strike_factor": 0.2,
         "rounds": {"0.5": 53}}))
    (source / "metro_stop_times.parquet").write_bytes(b"big table not served")

    manifest = build_bundle(source, target)

    assert set(manifest["files"]) == set(REQUIRED + FORECAST)
    assert not (target / "metro_stop_times.parquet").exists()
    assert manifest["files"]["stations.parquet"]["bytes"] == 10
    assert len(manifest["files"]["stations.parquet"]["sha256"]) == 64
    assert manifest["forecast"] == {"cutoff": "2026-06-30", "forecast_period": ["2026-07-01", "2027-06-30"],
                                    "strike_factor": 0.2}
    assert json.loads((target / MANIFEST).read_text())["total_bytes"] == manifest["total_bytes"]


def test_bundle_without_forecast_and_with_missing_graph(tmp_path):
    source = tmp_path / "processed"
    fill(source, REQUIRED)
    manifest = build_bundle(source, tmp_path / "serving")
    assert set(manifest["files"]) == set(REQUIRED) and "forecast" not in manifest

    (source / "metro_edges.parquet").unlink()
    with pytest.raises(FileNotFoundError, match="metro_edges.parquet"):
        build_bundle(source, tmp_path / "other")


def test_bundle_refuses_to_grow_too_big(tmp_path, monkeypatch):
    source = tmp_path / "processed"
    fill(source, REQUIRED)
    monkeypatch.setattr(serving, "MAX_BUNDLE_BYTES", 20)
    with pytest.raises(ValueError, match="too big to version"):
        build_bundle(source, tmp_path / "serving")


def test_data_dir_prefers_override_then_processed_then_serving(tmp_path, monkeypatch):
    monkeypatch.setattr(serving, "optional_env", lambda name: str(tmp_path / "custom"))
    assert data_dir() == tmp_path / "custom"

    monkeypatch.setattr(serving, "optional_env", lambda name: None)
    monkeypatch.setattr(serving, "PROCESSED_DIR", tmp_path / "processed")
    monkeypatch.setattr(serving, "SERVING_DIR", tmp_path / "serving")
    assert data_dir() == tmp_path / "serving"
    fill(tmp_path / "processed", ["stations.parquet"])
    assert data_dir() == tmp_path / "processed"


def test_main(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["serving"])
    monkeypatch.setattr(serving, "build_bundle", lambda: {"files": {}, "total_bytes": 0})
    assert serving.main() == 0

    def missing():
        raise FileNotFoundError("missing")

    monkeypatch.setattr(serving, "build_bundle", missing)
    assert serving.main() == 1
