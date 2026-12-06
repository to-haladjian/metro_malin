"""Read IDFM daily validation files into one clean table of metro entries per station and day.

The publisher changed the file format almost every year. Observed variants:

| Variant              | Values seen                                                      |
|----------------------|------------------------------------------------------------------|
| container            | tab or ';' separated text in yearly zips, .xlsx (2025), API CSV   |
| encoding             | UTF-8, UTF-8 with BOM, UTF-16 with BOM, Windows-1252              |
| station id column    | ID_REFA_LDA, lda, ID_ZDC, ID_ZdC, ida                             |
| date                 | 01/07/2019, 01/07/24, 2024-10-01, 2025-01-01 00:00:00             |
| counts / ids         | "2 093" (space as thousands separator), "71379.0"                 |

Every variant is normalised to the same columns (`CANONICAL_COLUMNS`).

Station identity: the ZdC id ("zone de correspondance", the GTFS `parent_station`) is NOT
reliable over time. Montparnasse (stop code 562) is published as ZdC 71139 in 2019, 74040
from mid-2022 to mid-2025, then 71139 again. Worse, in the same period some gates carry the
id of a NEIGHBOURING station (Buzenval's gate carries Avron's id, Mirabeau's carries
Javel's). The stop code within a network and the stop label stay right, so gates are keyed
on (network, stop code) and mapped to the most recent ZdC id that the current GTFS knows
(`station_code_map`). The line 14 extension stations shared with the Grand Paris Express
(Orly, Villejuif-Gustave Roussy, Saint-Denis Pleyel) are published as separate networks.
"""

import io
import logging
import re
import unicodedata
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

CANONICAL_COLUMNS = ["date", "trns", "res", "station_code", "station_label", "zdc_id", "category", "validations"]
# (operator, network) codes carrying metro gates. RATP rail (100, 110) also covers RATP-run
# RER-only stations; those are dropped by the GTFS station mapping.
METRO_NETWORK = ("100", "110")
METRO_NETWORKS = {METRO_NETWORK, ("760", "760"), ("761", "761"), ("762", "762")}
GATE_KEY = ["trns", "res", "station_code"]

_COLUMN_ALIASES = {
    "jour": "date",
    "code_stif_trns": "trns",
    "code_stif_res": "res",
    "code_stif_arret": "station_code",
    "libelle_arret": "station_label",
    "id_refa_lda": "zdc_id",
    "lda": "zdc_id",
    "id_zdc": "zdc_id",
    "ida": "zdc_id",
    "categorie_titre": "category",
    "nb_vald": "validations",
}
_DATE_FORMATS = (
    (re.compile(r"^\d{4}-\d{2}-\d{2}"), "%Y-%m-%d"),
    (re.compile(r"^\d{2}/\d{2}/\d{4}$"), "%d/%m/%Y"),
    (re.compile(r"^\d{2}/\d{2}/\d{2}$"), "%d/%m/%y"),
)
_SPACES = r"[\s  ]"


class ValidationFormatError(ValueError):
    """A validation file does not match any known variant."""


# ---------------------------------------------------------------------------
# Low-level readers
# ---------------------------------------------------------------------------


def decode(raw: bytes) -> str:
    """Decode a text file whose encoding is not declared (BOM first, then UTF-8, then Windows-1252)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def read_text_table(raw: bytes) -> pd.DataFrame:
    """Read a delimited text file, guessing the separator from the header line."""
    text = decode(raw)
    header = text.split("\n", 1)[0]
    sep = ";" if header.count(";") > header.count("\t") else "\t"
    return pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False)


def read_excel_table(raw: bytes) -> pd.DataFrame:
    return pd.read_excel(io.BytesIO(raw), engine="calamine", dtype=str).fillna("")


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------


def _clean_code(values: pd.Series) -> pd.Series:
    """'100.0' -> '100', ' ND ' -> 'ND'."""
    return values.astype(str).str.strip().str.replace(r"\.0$", "", regex=True)


def parse_dates(values: pd.Series) -> pd.Series:
    """Parse a column using the single date format that its first value matches."""
    values = values.astype(str).str.strip()
    first = values[values != ""].iloc[0]
    for pattern, fmt in _DATE_FORMATS:
        if pattern.match(first):
            text = values.str[:10] if fmt == "%Y-%m-%d" else values
            parsed = pd.to_datetime(text, format=fmt, errors="coerce")
            if parsed.isna().any():
                bad = values[parsed.isna()].unique()[:5]
                raise ValidationFormatError(f"dates not matching {fmt}: {list(bad)}")
            return parsed
    raise ValidationFormatError(f"unknown date format: {first!r}")


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Map any known variant to `CANONICAL_COLUMNS`, with typed values."""
    df = df.rename(columns=lambda c: _COLUMN_ALIASES.get(c.strip().lstrip("﻿").lower(), c.strip().lower()))
    missing = set(CANONICAL_COLUMNS) - set(df.columns)
    if missing:
        raise ValidationFormatError(f"missing columns {sorted(missing)} in {list(df.columns)}")
    df = df[CANONICAL_COLUMNS].copy()

    df["date"] = parse_dates(df["date"])
    for col in ("trns", "res", "station_code"):
        df[col] = _clean_code(df[col])
    df["station_label"] = df["station_label"].astype(str).str.strip()
    df["category"] = df["category"].astype(str).str.strip()
    zdc = _clean_code(df["zdc_id"])
    df["zdc_id"] = pd.to_numeric(zdc.where(zdc.str.fullmatch(r"\d+"), None), errors="coerce").astype("Int64")
    counts = df["validations"].astype(str).str.replace(_SPACES, "", regex=True).str.replace(r"\.0$", "", regex=True)
    df["validations"] = pd.to_numeric(counts, errors="coerce").astype("Int64")
    unreadable = df["validations"].isna().sum()
    if unreadable:
        logger.warning("Unreadable validation counts dropped", extra={"extra": {"rows": int(unreadable)}})
        df = df[df["validations"].notna()]
    return df


# ---------------------------------------------------------------------------
# Files and archives
# ---------------------------------------------------------------------------


def is_daily_member(name: str) -> bool:
    """Daily-count members of a yearly archive (the PROFIL_FER members are hourly profiles)."""
    base = name.rsplit("/", 1)[-1].upper()
    return "NB_FER" in base and base.rstrip().endswith((".TXT", ".XLSX", ".CSV"))


def read_member(name: str, raw: bytes) -> pd.DataFrame:
    table = read_excel_table(raw) if name.lower().rstrip().endswith(".xlsx") else read_text_table(raw)
    return normalize(table)


def iter_archive(path: Path) -> Iterator[tuple[str, pd.DataFrame]]:
    """Yield (member name, normalised frame) for each daily-count file of a yearly archive."""
    with zipfile.ZipFile(path) as zf:
        for name in sorted(zf.namelist()):
            if is_daily_member(name):
                yield name, read_member(name, zf.read(name))


def metro_gate_entries(df: pd.DataFrame) -> pd.DataFrame:
    """Keep metro networks and sum all ticket categories per gate (network, stop code) and day."""
    networks = pd.Series(list(zip(df["trns"], df["res"])), index=df.index)
    metro = df[networks.isin(METRO_NETWORKS)]
    return (
        metro.groupby(["date", *GATE_KEY], as_index=False)
        .agg(
            entries=("validations", "sum"),
            zdc_id=("zdc_id", "first"),  # first non-null id of that gate on that day
            station_label=("station_label", "first"),
        )
        .astype({"entries": "int64"})
    )


def combine_sources(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """Concatenate per-source gate tables; a date already covered by an earlier source is skipped.

    Sources are given in priority order (yearly archives first, then the rolling quarterly
    datasets), so a quarter published both ways is counted once.
    """
    kept: list[pd.DataFrame] = []
    covered: set = set()
    for frame in frames:
        new = frame[~frame["date"].isin(covered)]
        covered.update(new["date"].unique())
        kept.append(new)
    combined = pd.concat(kept, ignore_index=True).sort_values(["date", *GATE_KEY], ignore_index=True)
    duplicated = combined.duplicated(["date", *GATE_KEY]).sum()
    if duplicated:
        raise ValidationFormatError(f"{duplicated} duplicated (date, gate) rows after combining sources")
    return combined


def station_code_map(gates: pd.DataFrame, metro_ids: set[int]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Map each gate to one GTFS metro station.

    A gate takes the most recent ZdC id it was published under among those the current GTFS
    knows (ties broken by entries): the 2022-2025 files carry stale or neighbouring ids, the
    recent ones agree with the GTFS. Returns (mapping, unmatched): unmatched gates never
    carry a GTFS metro id (RER-only RATP stations, the Montmartre funicular, ...).
    """
    known = gates[gates["zdc_id"].isin(metro_ids)]
    votes = known.groupby([*GATE_KEY, "zdc_id"], as_index=False).agg(
        last_seen=("date", "max"), entries=("entries", "sum")
    )
    votes = votes.sort_values(["last_seen", "entries"], ascending=False)
    candidates = votes.groupby(GATE_KEY)["zdc_id"].nunique().rename("candidate_ids")
    totals = gates.groupby(GATE_KEY, as_index=False).agg(
        station_label=("station_label", "last"), entries=("entries", "sum")
    )
    mapping = (
        votes.drop_duplicates(GATE_KEY)[[*GATE_KEY, "zdc_id"]]
        .merge(candidates, on=GATE_KEY)
        .merge(totals[[*GATE_KEY, "station_label"]], on=GATE_KEY)
        .astype({"zdc_id": "int64"})
        .reset_index(drop=True)
    )
    unmatched = (
        totals.merge(mapping[GATE_KEY], on=GATE_KEY, how="left", indicator=True)
        .query("_merge == 'left_only'")
        .drop(columns="_merge")
        .sort_values("entries", ascending=False, ignore_index=True)
    )
    return mapping, unmatched


def _name_tokens(text: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().upper()
    return {t for t in re.split(r"[^A-Z0-9]+", plain) if len(t) >= 3}


def label_mismatches(mapping: pd.DataFrame, stations: pd.DataFrame) -> pd.DataFrame:
    """Gates whose label shares no word (or word prefix) with the mapped station name.

    Labels are abbreviated ("PORTE D.CLIGN."), so a label word matching the start of a
    station-name word counts as shared. The result is for review, not a failure.
    """
    names = stations.set_index("zdc_id")["name"]
    rows = []
    for gate in mapping.itertuples():
        label, name = _name_tokens(gate.station_label), _name_tokens(names.get(gate.zdc_id, ""))
        if not any(n.startswith(t) or t.startswith(n) for t in label for n in name):
            rows.append({"station_code": gate.station_code, "label": gate.station_label,
                         "zdc_id": gate.zdc_id, "station": names.get(gate.zdc_id)})
    return pd.DataFrame(rows, columns=["station_code", "label", "zdc_id", "station"])


def station_daily_entries(gates: pd.DataFrame, mapping: pd.DataFrame) -> pd.DataFrame:
    """Sum mapped gates into entries per (date, station)."""
    mapped = gates.drop(columns=["zdc_id", "station_label"]).merge(
        mapping[[*GATE_KEY, "zdc_id"]], on=GATE_KEY, how="inner"
    )
    return (
        mapped.groupby(["date", "zdc_id"], as_index=False)["entries"].sum()
        .sort_values(["date", "zdc_id"], ignore_index=True)
    )
