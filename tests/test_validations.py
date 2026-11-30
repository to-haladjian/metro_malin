import io
import zipfile

import pandas as pd
import pytest

from metro_malin.data.validations import (
    ValidationFormatError,
    combine_sources,
    decode,
    is_daily_member,
    iter_archive,
    label_mismatches,
    metro_gate_entries,
    normalize,
    read_text_table,
    station_code_map,
    station_daily_entries,
)

HEADER_2019 = "\t".join([
    "JOUR", "CODE_STIF_TRNS", "CODE_STIF_RES", "CODE_STIF_ARRET",
    "LIBELLE_ARRET", "ID_REFA_LDA", "CATEGORIE_TITRE", "NB_VALD",
])
ROWS_2019 = [
    "01/07/2019\t100\t110\t1\tPORTE MAILLOT\t71379\tNAVIGO\t155",
    "01/07/2019\t100\t110\t1\tPORTE MAILLOT\t71379\tIMAGINE R\t45",
    "01/07/2019\t800\t803\t3\tABLON\t69554\tNAVIGO\t10",
]


def text_file(header: str, rows: list[str], encoding: str = "utf-8") -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode(encoding)


# ---------------------------------------------------------------------------
# Reading every published variant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_decode_handles_every_observed_encoding(encoding):
    assert decode("JOUR;LIBELLE\n01/01/2024;CONTRAT SOLIDARITÉ".encode(encoding)).endswith("SOLIDARITÉ")


def test_read_text_table_detects_separator():
    tab = read_text_table(text_file(HEADER_2019, ROWS_2019))
    semicolon = read_text_table(text_file(HEADER_2019.replace("\t", ";"), [r.replace("\t", ";") for r in ROWS_2019]))
    assert list(tab.columns) == list(semicolon.columns)
    assert len(tab) == len(semicolon) == 3


@pytest.mark.parametrize("id_column, date, count, zdc, expected_zdc", [
    ("ID_REFA_LDA", "01/07/2019", "155", "71379", 71379),
    ("lda", "01/07/2022", "155", "71379", 71379),
    ("ID_ZDC", "01/07/24", "2 093", "71379", 71379),
    ("ID_ZdC", "2025-01-01 00:00:00", "2 093", "71379.0", 71379),
    ("ida", "2026-01-12", "10", "ND", None),
])
def test_normalize_maps_every_variant(id_column, date, count, zdc, expected_zdc):
    raw = pd.DataFrame([{
        "JOUR": date, "CODE_STIF_TRNS": "100.0", "CODE_STIF_RES": "110", "CODE_STIF_ARRET": "1",
        "LIBELLE_ARRET": "PORTE MAILLOT ", id_column: zdc, "CATEGORIE_TITRE": "Navigo", "NB_VALD": count,
    }])
    row = normalize(raw).iloc[0]
    assert row["date"].month in (1, 7)
    assert row["trns"] == "100" and row["station_label"] == "PORTE MAILLOT"
    assert row["validations"] in (155, 2093, 10)
    assert (pd.isna(row["zdc_id"]) if expected_zdc is None else row["zdc_id"] == expected_zdc)


def test_normalize_drops_unreadable_counts():
    raw = pd.DataFrame({"jour": ["2024-01-01"] * 2, "code_stif_trns": ["100"] * 2, "code_stif_res": ["110"] * 2,
                        "code_stif_arret": ["1"] * 2, "libelle_arret": ["X"] * 2, "ida": ["1"] * 2,
                        "categorie_titre": ["A"] * 2, "nb_vald": ["12", "Moins de 5"]})
    assert normalize(raw)["validations"].tolist() == [12]


def test_normalize_rejects_unknown_layouts():
    with pytest.raises(ValidationFormatError, match="missing columns"):
        normalize(pd.DataFrame({"JOUR": ["01/01/2024"]}))
    bad_date = pd.DataFrame([{"jour": "Jan 1st", "code_stif_trns": "100", "code_stif_res": "110",
                              "code_stif_arret": "1", "libelle_arret": "X", "ida": "1",
                              "categorie_titre": "A", "nb_vald": "1"}])
    with pytest.raises(ValidationFormatError, match="unknown date format"):
        normalize(bad_date)


def test_is_daily_member():
    assert is_daily_member("data-rf-2023/2023_S1_NB_FER .txt")
    assert is_daily_member("data-rf-2025/T1 FER/2025_T1_NB_FER.xlsx")
    assert not is_daily_member("data-rf-2023/2023_S1_PROFIL_FER.txt")
    assert not is_daily_member("data-rf-2024/")


def test_iter_archive_reads_only_daily_members(tmp_path):
    path = tmp_path / "data-rf-2019.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("data-rf-2019/2019_S2_NB_FER.txt", text_file(HEADER_2019, ROWS_2019, "utf-16"))
        zf.writestr("data-rf-2019/2019_S2_PROFIL_FER.txt", "not read")
    members = list(iter_archive(path))
    assert [name for name, _ in members] == ["data-rf-2019/2019_S2_NB_FER.txt"]
    assert members[0][1]["validations"].sum() == 210


# ---------------------------------------------------------------------------
# Gates, sources and station mapping
# ---------------------------------------------------------------------------


def gate_rows(rows):
    return pd.DataFrame(rows, columns=["date", "trns", "res", "station_code", "zdc_id", "station_label", "entries"]) \
        .assign(date=lambda d: pd.to_datetime(d["date"]), zdc_id=lambda d: d["zdc_id"].astype("Int64"))


def test_metro_gate_entries_keeps_metro_networks_and_sums_categories():
    df = normalize(read_text_table(text_file(HEADER_2019, ROWS_2019 + [
        "01/07/2019\t761\t761\t00490907\tVillejuif Institut G\t478860\tNAVIGO\t7",
    ])))
    gates = metro_gate_entries(df)
    assert gates[["station_code", "entries"]].values.tolist() == [["1", 200], ["00490907", 7]]


def test_combine_sources_counts_an_overlapping_day_once():
    archive = gate_rows([("2025-09-30", "100", "110", "1", 71379, "PORTE MAILLOT", 100)])
    quarter = gate_rows([
        ("2025-09-30", "100", "110", "1", 71379, "PORTE MAILLOT", 999),
        ("2026-01-01", "100", "110", "1", 71379, "PORTE MAILLOT", 50),
    ])
    combined = combine_sources([archive, quarter])
    assert combined["entries"].tolist() == [100, 50]


def test_station_code_map_prefers_the_most_recent_gtfs_id():
    """Mid-2022 to mid-2025, Buzenval's gate (121) carries Avron's id; the recent files fix it."""
    buzenval, avron, funicular_zdc = 479928, 71697, 73848
    gates = gate_rows([
        ("2022-01-03", "100", "110", "121", buzenval, "BUZENVAL", 5000),
        ("2023-03-01", "100", "110", "121", avron, "BUZENVAL", 4000),
        ("2024-03-01", "100", "110", "121", avron, "BUZENVAL", 4000),
        ("2026-03-01", "100", "110", "121", buzenval, "BUZENVAL", 3000),
        ("2026-03-01", "100", "110", "44", avron, "AVRON", 2000),
        ("2026-03-01", "100", "110", "1017", funicular_zdc, "FUNICULAIRE", 900),
    ])
    mapping, unmatched = station_code_map(gates, metro_ids={buzenval, avron})

    by_code = mapping.set_index("station_code")["zdc_id"].to_dict()
    assert by_code == {"121": buzenval, "44": avron}
    assert mapping.set_index("station_code").loc["121", "candidate_ids"] == 2
    assert unmatched["station_label"].tolist() == ["FUNICULAIRE"]

    daily = station_daily_entries(gates, mapping)
    per_station = daily.groupby("zdc_id")["entries"].sum().to_dict()
    assert per_station == {buzenval: 16000, avron: 2000}


def test_station_daily_entries_sums_gates_of_one_station():
    gates = gate_rows([
        ("2026-03-01", "100", "110", "497", 70645, "MAISON BLANCHE", 300),
        ("2026-03-01", "100", "110", "44057", 70645, "MAISON BLANCHE", 700),
    ])
    mapping, _ = station_code_map(gates, metro_ids={70645})
    assert station_daily_entries(gates, mapping)["entries"].tolist() == [1000]


def test_label_mismatches_flags_a_wrong_station_but_accepts_abbreviations():
    stations = pd.DataFrame({"zdc_id": [1, 2, 3], "name": ["Avron", "Porte de Clignancourt", "Saint-Ouen"]})
    mapping = pd.DataFrame({
        "station_code": ["121", "690", "1229"],
        "station_label": ["BUZENVAL", "PORTE D.CLIGN.", "CLICHY ST-OUEN"],
        "zdc_id": [1, 2, 3],
    })
    flagged = label_mismatches(mapping, stations)
    assert flagged["label"].tolist() == ["BUZENVAL"]


def test_csv_export_round_trip():
    """The quarterly API exports are ';' CSV with lowercase headers and a BOM."""
    raw = "﻿jour;code_stif_trns;code_stif_res;code_stif_arret;ida;libelle_arret;categorie_titre;nb_vald\n" \
          "2026-01-12;100;110;1;71379.0;PORTE MAILLOT;Forfait Navigo;469\n"
    df = normalize(read_text_table(raw.encode("utf-8")))
    assert df.iloc[0][["zdc_id", "validations"]].tolist() == [71379, 469]
    assert io  # keep import used for readers relying on BytesIO
