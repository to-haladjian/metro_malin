"""Station names as people write them -> GTFS metro stations.

Travellers and traffic messages write "Pte de Vanves", "St Lazare", "chatelet", "CDG Etoile",
"Bagneux–Lucie Aubrac". Names are compared after normalisation (accents, case, punctuation,
common abbreviations) with rapidfuzz, and the answer says whether the match is safe to use or
needs a confirmation.

Used by the agent's `find_station` tool; the traffic-message extractor links the station names
it finds with the same code.
"""

import re
import unicodedata
from dataclasses import dataclass

import pandas as pd
from rapidfuzz import fuzz, process

ABBREVIATIONS = {
    "pte": "porte", "st": "saint", "ste": "sainte", "bd": "boulevard", "av": "avenue", "pl": "place",
    "cdg": "charles de gaulle", "gde": "grande", "mal": "marechal", "pres": "president", "univ": "universite",
}
_SEPARATORS = re.compile(r"[\s\-–—/'’.,()]+")
# A match is used directly when it scores at least this much and clearly ahead of the next one.
CONFIDENT_SCORE = 88.0
CONFIDENT_GAP = 6.0


def fold(text: str) -> str:
    """Lowercase without accents, for forgiving comparisons."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


# Words too common in station names to show that the traveller named a given station.
GENERIC_WORDS = {"gare", "porte", "place", "saint", "sainte", "de", "du", "des", "la", "le", "les", "l", "d",
                 "et", "sur", "avenue", "boulevard", "rue", "pont", "mairie", "station", "metro"}
MENTION_SCORE = 85.0


def mentioned(station_name: str, text: str) -> bool:
    """Does `text` name this station? Each distinctive word of the name is looked for in the text,
    allowing typos ("abesses" for Abbesses, "trocadero"); a name made only of generic words must
    appear whole."""
    words = normalize(station_name).split()
    distinctive = [w for w in words if w not in GENERIC_WORDS and len(w) >= 3] or [" ".join(words)]
    haystack = normalize(text)
    return any(fuzz.partial_ratio(word, haystack) >= MENTION_SCORE for word in distinctive)


def normalize(name: str) -> str:
    """Split on separators first, then fold: folding to ASCII would delete the en dash of
    "Bagneux–Lucie Aubrac" and the curly apostrophe of "Gare de l’Est", gluing words together."""
    tokens = [fold(token) for token in _SEPARATORS.split(name) if token]
    tokens = [token for token in tokens if token]
    return " ".join(ABBREVIATIONS.get(token, token) for token in tokens)


@dataclass(frozen=True)
class Candidate:
    zdc_id: int
    name: str
    lines: tuple[str, ...]
    score: float


@dataclass(frozen=True)
class Match:
    query: str
    candidates: tuple[Candidate, ...]

    @property
    def confident(self) -> bool:
        if not self.candidates:
            return False
        best = self.candidates[0].score
        second = self.candidates[1].score if len(self.candidates) > 1 else 0.0
        return best >= CONFIDENT_SCORE and best - second >= CONFIDENT_GAP

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.confident else None


class StationLinker:
    def __init__(self, stations: pd.DataFrame):
        """`stations`: columns zdc_id, name, lines ("1|4|7")."""
        self._rows = list(zip(stations["zdc_id"].astype(int), stations["name"], stations["lines"].astype(str)))
        self._keys = [normalize(name) for _, name, _ in self._rows]

    def link(self, text: str, limit: int = 3) -> Match:
        query = normalize(text)
        if not query:
            return Match(text, ())
        hits = process.extract(query, self._keys, scorer=_score, limit=limit)
        candidates = tuple(
            Candidate(self._rows[i][0], self._rows[i][1], tuple(self._rows[i][2].split("|")), round(score, 1))
            for _, score, i in hits
        )
        return Match(text, candidates)


def _score(query: str, key: str, **_) -> float:
    """Whole-name similarity, with credit for a query that is a complete part of the name
    ("montparnasse" for "gare montparnasse") but not for a lone short token."""
    full = fuzz.ratio(query, key)
    if len(query) >= 4 and (key.startswith(query + " ") or key.endswith(" " + query) or f" {query} " in key):
        return max(full, 92.0)
    return max(full, fuzz.token_set_ratio(query, key) - 5)
