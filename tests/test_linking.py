import pandas as pd
import pytest

from metro_malin.linking import StationLinker, fold, mentioned, normalize

STATIONS = pd.DataFrame({
    "zdc_id": [1, 2, 3, 4, 5, 6, 7, 8],
    "name": ["Châtelet", "Les Halles", "Porte de Vanves", "Porte de Vincennes", "Gare Saint-Lazare",
             "Saint-Denis - Université", "Basilique de Saint-Denis", "Charles de Gaulle - Étoile"],
    "lines": ["1|4|7|11|14", "4", "13", "1", "3|12|13|14", "13", "13", "1|2|6"],
})


@pytest.fixture(scope="module")
def linker() -> StationLinker:
    return StationLinker(STATIONS)


def test_normalize_folds_accents_punctuation_and_abbreviations():
    assert fold("Châtelet") == "chatelet"
    assert normalize("Pte de Vanves") == "porte de vanves"
    assert normalize("St-Lazare") == "saint lazare"
    assert normalize("Bagneux–Lucie Aubrac") == "bagneux lucie aubrac"
    assert normalize("CDG Étoile") == "charles de gaulle etoile"
    assert normalize("Gare de l’Est") == normalize("Gare de l'Est") == "gare de l est"


@pytest.mark.parametrize(
    "text, expected",
    [("chatelet", "Châtelet"), ("Pte de Vanves", "Porte de Vanves"), ("st lazare", "Gare Saint-Lazare"),
     ("CDG Etoile", "Charles de Gaulle - Étoile"), ("saint denis universite", "Saint-Denis - Université")],
)
def test_confident_matches(linker, text, expected):
    match = linker.link(text)
    assert match.confident
    assert match.best.name == expected
    assert match.candidates[0].lines


@pytest.mark.parametrize("text", ["Saint-Denis", "tour eiffel", "", "   "])
def test_ambiguous_or_unknown_names_are_not_guessed(linker, text):
    match = linker.link(text)
    assert not match.confident
    assert match.best is None


def test_ambiguous_name_lists_the_candidates(linker):
    names = {c.name for c in linker.link("Saint-Denis").candidates}
    assert {"Saint-Denis - Université", "Basilique de Saint-Denis"} <= names


@pytest.mark.parametrize(
    "station, text, expected",
    [("Gare de Lyon", "Trajet vers Gare de Lyon", True), ("Châtelet", "Trajet vers Gare de Lyon", False),
     ("Abbesses", "abesses -> odeon", True), ("Trocadéro", "How do I get from Trocadero to Bercy?", True),
     ("Porte de Vanves", "Je suis à Pte de Vanves", True), ("Bir-Hakeim", "Je veux aller à la tour Eiffel", False),
     ("Charles de Gaulle - Étoile", "CDG Etoile et Place d'Italie", True)],
)
def test_mentioned_finds_named_stations_and_only_them(station, text, expected):
    assert mentioned(station, text) is expected
