import json

import pytest

from metro_malin import tracking
from metro_malin.forecast import evaluate as evaluate_module
from metro_malin.forecast.evaluate import BASELINES, settings
from metro_malin.tracking import (
    enabled,
    flatten,
    git_commit,
    git_dirty,
    log_dict,
    log_metrics,
    log_params,
    tracked_run,
)


def test_flatten_keeps_numbers_and_intervals_only():
    report = {"test": {"wape": 0.12, "rounds": {"0.5": 53}, "ci95": [-0.01, 0.02], "cutoff": "2025-06-30",
                       "cold": [478860], "ok": True}}
    assert flatten(report) == {"test.wape": 0.12, "test.rounds.0.5": 53.0, "test.ci95.low": -0.01,
                               "test.ci95.high": 0.02}


def test_tracking_off_is_a_no_op():
    assert not enabled()  # switched off for every test by conftest
    with tracked_run("anything", "run") as run_id:
        assert run_id is None
        log_params({"a": 1})
        log_metrics({"b": 2.0})
        log_dict({"c": 3}, "c.json")


def test_git_commit_is_a_short_hash_or_none():
    commit = git_commit()
    assert commit is None or (4 <= len(commit) <= 12 and commit.isalnum())
    assert git_dirty() in (True, False, None)


@pytest.fixture
def local_mlflow(tmp_path, monkeypatch):
    mlflow = pytest.importorskip("mlflow")
    monkeypatch.setenv("METRO_MALIN_TRACKING", "on")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path / 'mlflow.db'}")
    monkeypatch.setattr(tracking, "ARTIFACT_ROOT", tmp_path / "mlruns")
    yield mlflow
    mlflow.set_tracking_uri(None)


def test_a_tracked_run_records_params_metrics_and_files(local_mlflow, tmp_path):
    report_file = tmp_path / "report.json"
    report_file.write_text("{}")

    with tracked_run("unit-test", "first", tags={"purpose": "test"}) as run_id:
        log_params({"quantiles": (0.5, 0.9)})
        log_metrics({"test.wape": 0.12})
        log_dict({"x": 1}, "dict.json")
        tracking.log_file(report_file, "reports")

    run = local_mlflow.MlflowClient().get_run(run_id)
    assert run.data.params == {"quantiles": "(0.5, 0.9)"}
    assert run.data.metrics == {"test.wape": 0.12}
    assert run.data.tags["purpose"] == "test"
    assert "git_commit" in run.data.tags
    assert run.data.tags["git_dirty"] in ("true", "false", "unknown")
    artifacts = {a.path for a in local_mlflow.MlflowClient().list_artifacts(run_id)}
    assert {"dict.json", "reports"} <= artifacts


def test_evaluation_main_logs_settings_and_scores(local_mlflow, tmp_path, monkeypatch):
    fold = {"segments": {"all": {c: {"wape": 0.1} for c in ("p50", *BASELINES)}},
            "p90_coverage": 0.9, "model_vs_best_baseline": {"wape_gap": 0.01, "ci95": [0.0, 0.02]}}
    monkeypatch.setattr(evaluate_module, "evaluate",
                        lambda: {"data": {"last_day": "2026-06-30", "rows": 10}, "validation": fold, "test": fold})
    monkeypatch.setattr("sys.argv", ["evaluate", "--out", str(tmp_path / "report.json")])

    assert evaluate_module.main() == 0

    client = local_mlflow.MlflowClient()
    experiment = client.get_experiment_by_name("forecast-evaluation")
    (run,) = client.search_runs([experiment.experiment_id])
    assert run.data.metrics["test.segments.all.p50.wape"] == 0.1
    assert run.data.metrics["test.model_vs_best_baseline.ci95.high"] == 0.02
    assert run.data.params["data.last_day"] == "2026-06-30"
    assert run.data.params["test.cutoff"] == "2025-06-30"
    assert json.loads((tmp_path / "report.json").read_text())["data"]["rows"] == 10


def test_settings_describe_the_run():
    params = settings()
    assert params["lgbm.objective"] == "quantile"
    assert "ref_level" in params["features"]
    assert params["validation.period"] == "2025-07-01..2025-12-31"
