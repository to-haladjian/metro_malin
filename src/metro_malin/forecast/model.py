"""LightGBM quantile models of the log ratio of entries to the station's reference level.

P50 is the forecast; P90 is the "busy" scenario used for an asymmetric cost: sending someone
into a crowd that was under-predicted is worse than an unneeded detour. Quantiles of a log
ratio give quantiles of entries, since the transform is increasing.
"""

from dataclasses import dataclass, field

import lightgbm as lgb
import numpy as np
import pandas as pd

from metro_malin.forecast.features import CATEGORICAL, FEATURES

QUANTILES = (0.5, 0.9)
PARAMS = {
    "objective": "quantile",
    "learning_rate": 0.05,
    "num_leaves": 63,
    "min_data_in_leaf": 50,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 1.0,
    "verbose": -1,
    "seed": 13,
}
MAX_ROUNDS = 2000
EARLY_STOPPING_ROUNDS = 100


def _matrix(frame: pd.DataFrame, station_codes: dict[int, int]) -> pd.DataFrame:
    """Model inputs; station ids become small integer codes (LightGBM categorical)."""
    X = frame[FEATURES].copy()
    X["zdc_id"] = X["zdc_id"].map(station_codes).fillna(-1).astype(int)
    return X


@dataclass
class QuantileForecaster:
    station_codes: dict[int, int]
    models: dict[float, lgb.Booster] = field(default_factory=dict)

    @property
    def rounds(self) -> dict[float, int]:
        return {alpha: model.best_iteration or model.current_iteration() for alpha, model in self.models.items()}

    def predict(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Entries at each quantile, as columns p50, p90 (P90 never below P50)."""
        X = _matrix(frame, self.station_codes)
        out = pd.DataFrame(index=frame.index)
        for alpha, model in self.models.items():
            ratio = model.predict(X, num_iteration=model.best_iteration or None)
            out[f"p{round(alpha * 100)}"] = np.expm1(frame["ref_level"].to_numpy() + ratio).clip(min=0)
        if {"p50", "p90"} <= set(out.columns):
            out["p90"] = out[["p50", "p90"]].max(axis=1)
        return out


def fit(
    train: pd.DataFrame,
    *,
    valid: pd.DataFrame | None = None,
    rounds: dict[float, int] | None = None,
    quantiles: tuple[float, ...] = QUANTILES,
    params: dict | None = None,
) -> QuantileForecaster:
    """Train one model per quantile.

    With `valid`, the number of rounds is chosen by early stopping on it; otherwise `rounds`
    (from a previous validation run) or MAX_ROUNDS is used.
    """
    station_codes = {zdc: code for code, zdc in enumerate(sorted(train["zdc_id"].unique()))}
    forecaster = QuantileForecaster(station_codes)
    X = _matrix(train, station_codes)
    for alpha in quantiles:
        settings = {**PARAMS, **(params or {}), "alpha": alpha}
        data = lgb.Dataset(X, train["target"], categorical_feature=CATEGORICAL, free_raw_data=False)
        if valid is not None:
            valid_data = lgb.Dataset(_matrix(valid, station_codes), valid["target"], reference=data)
            model = lgb.train(
                settings, data, num_boost_round=MAX_ROUNDS, valid_sets=[valid_data],
                callbacks=[lgb.early_stopping(EARLY_STOPPING_ROUNDS, verbose=False)],
            )
        else:
            model = lgb.train(settings, data, num_boost_round=(rounds or {}).get(alpha, MAX_ROUNDS))
        forecaster.models[alpha] = model
    return forecaster
