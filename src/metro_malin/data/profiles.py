"""Hourly validation profiles per station and IDFM day type.

A profile gives the share of a day's validations in each one-hour slot ("6H-7H" -> 6).
Profiles are published per gate (network, stop code) and mapped to stations with the same
mapping as daily entries. A station with several gates gets the unweighted mean of its
gates, renormalised so that each (station, day type) sums to 1. The four rolling quarters
are averaged the same way, smoothing seasonal differences.
"""

from pathlib import Path

import pandas as pd

from metro_malin.data.validations import GATE_KEY, METRO_NETWORKS, _clean_code, read_text_table

_ALIASES = {"code_stif_trns": "trns", "code_stif_res": "res", "code_stif_arret": "station_code",
            "cat_jour": "day_type", "trnc_horr_60": "slot", "pourcentage_validations": "share_pct"}


def normalize_profiles(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns=lambda c: _ALIASES.get(c.strip().lstrip("﻿").lower(), c.strip().lower()))
    for col in GATE_KEY:
        df[col] = _clean_code(df[col])
    networks = pd.Series(list(zip(df["trns"], df["res"])), index=df.index)
    df = df[networks.isin(METRO_NETWORKS)]
    hour = df["slot"].str.extract(r"^(\d{1,2})H", expand=False)
    share = pd.to_numeric(df["share_pct"].astype(str).str.replace(",", "."), errors="coerce")
    out = df[GATE_KEY].assign(
        day_type=df["day_type"].str.strip().str.upper(),
        hour=pd.to_numeric(hour, errors="coerce"),
        share=share / 100,
    )
    return out.dropna()


def average_profiles(frames: list[pd.DataFrame], mapping: pd.DataFrame) -> pd.DataFrame:
    """Mean share per (station, day type, hour) over all gates and inputs, renormalised to sum to 1."""
    stacked = pd.concat(frames, ignore_index=True).merge(mapping[[*GATE_KEY, "zdc_id"]], on=GATE_KEY)
    mean = stacked.groupby(["zdc_id", "day_type", "hour"], as_index=False)["share"].mean()
    totals = mean.groupby(["zdc_id", "day_type"])["share"].transform("sum")
    mean["share"] = mean["share"] / totals
    return mean.astype({"hour": "int64"})


def load_profiles(paths: list[Path], mapping: pd.DataFrame) -> pd.DataFrame:
    return average_profiles([normalize_profiles(read_text_table(p.read_bytes())) for p in paths], mapping)
