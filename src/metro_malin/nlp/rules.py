"""Rules approach: regular expressions and station-name patterns, written from the training messages
only (the test messages were never read while writing them).

Station names are runs of capitalised words joined by spaces, hyphens, slashes or small
connectors ("Asnières - Gennevilliers - Les Courtilles", "Porte de Saint-Cloud", "Conflans Ste-H."),
found after the words that introduce them ("entre", "à", "vers", "via"...). Each anchor's effect is
read from the verbs of its sentence, the strongest first, as the guide says.
"""

import re

from metro_malin.nlp.schema import Annotation, Span

_UPPER = "A-ZÀ-ÖØ-Þ"
_TOKEN = rf"(?:[ldLD]['’])?[{_UPPER}][\w.'’-]*"
_CONNECTOR = r"(?:de|du|des|la|le|les|en|sur|sous|aux?|l['’]|d['’])"
# A slash does not join names: "Versailles Château / St-Quentin" are two branches.
NAME = rf"{_TOKEN}(?:(?:\s*[-–]\s*|\s+)(?:{_CONNECTOR}\s*)*{_TOKEN})*"
_MONTHS = r"janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|novembre|décembre|decembre"
_WEEKDAY = r"(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)\s+"
DAY = rf"\d{{1,2}}(?:er)?(?:\s+(?:{_MONTHS})(?:\s+\d{{4}})?|/\d{{1,2}}(?:/\d{{2,4}})?)?"
TIME = r"\d{1,2}\s?[h:]\s?\d{0,2}"

# (pattern, {group: label}); earlier patterns win when two segments overlap.
_PATTERNS: list[tuple[re.Pattern, dict[str, str]]] = [
    (re.compile(r"sur (?:toute la ligne|l['’]ensemble de la ligne|le reste de la ligne)"), {"0": "WHOLE_LINE"}),
    (re.compile(rf"[Bb]us de remplacement[^.]*?\bentre\s+(?P<a>{NAME})\s+(?:et|<>)\s+(?P<b>{NAME})"),
     {"a": "BUS_FROM", "b": "BUS_TO"}),
    (re.compile(rf"(?:stationne(?:nt)?|n['’]est pas desservie?|ne (?:sont|seront) (?:plus |pas )?desservi[es]*|"
                rf"fermée?s?|accès à la station)\s+(?:à|en station de|de)?\s*(?P<a>{NAME})"), {"a": "STATION"}),
    (re.compile(rf"(?:[Ll]['’]arrêt|[Ll]a gare de|[Ll]a station)\s+(?P<a>{NAME})"), {"a": "STATION"}),
    (re.compile(rf"\bentre\s+(?P<a>{NAME})\s+(?:et|<>)\s+(?P<b>{NAME})(?P<rest>(?:\s*/\s*(?P<c>{NAME}))?)"),
     {"a": "FROM", "b": "TO", "c": "TO"}),
    (re.compile(rf"(?P<a>{NAME})\s+<>\s+(?P<b>{NAME})"), {"a": "FROM", "b": "TO"}),
    (re.compile(rf"\bde\s+(?P<a>{NAME})\s+vers\s+(?P<b>{NAME})"), {"a": "FROM", "b": "TO"}),
    (re.compile(rf"(?:en raison|en répercussion|suite)\s+d[e'’][^.]*?\bà\s+(?P<a>{NAME})"), {"a": "INCIDENT_AT"}),
    (re.compile(rf"\bvia\s+(?P<a>{NAME})"), {"a": "VIA"}),
    (re.compile(rf"(?:\bvers|en direction de)\s+(?P<a>{NAME})"), {"a": "DIRECTION"}),
    (re.compile(rf"[Rr]eprise (?:du trafic )?estimée\s*(?::|à)\s*(?P<a>[^.]*?{TIME})"), {"a": "RESUMPTION"}),
    (re.compile(rf"(?:à partir de|dès|à compter de)\s+(?P<a>{TIME})\b"), {"a": "START_TIME"}),
    (re.compile(rf"\bentre\s+(?P<a>{TIME})\s+et\s+(?P<b>{TIME})"), {"a": "START_TIME", "b": "END_TIME"}),
    (re.compile(rf"jusqu['’]à\s+(?P<a>{TIME})\b"), {"a": "END_TIME"}),
    (re.compile(rf"\bdu\s+(?:{_WEEKDAY})?(?P<a>{DAY})\s+au\s+(?:{_WEEKDAY})?(?P<b>{DAY})"),
     {"a": "START_DATE", "b": "END_DATE"}),
    (re.compile(rf"[Jj]usqu['’]au\s+(?:{_WEEKDAY})?(?P<a>{DAY})"), {"a": "END_DATE"}),
    (re.compile(rf"(?:^|[.:]\s*)(?:[Ll]e|[Dd]ès le|[Àà] partir du)\s+(?:{_WEEKDAY})?"
                rf"(?P<a>\d{{1,2}}(?:er)?\s+(?:{_MONTHS})(?:\s+\d{{4}})?)"), {"a": "START_DATE"}),
    (re.compile(r"[Rr]eport\s*:\s*(?P<a>[^.]+?)(?=\s+Les horaires|\.|$)"), {"a": "ALTERNATIVE"}),
]

# Verbs of a sentence -> effect of its anchors, the strongest first (guide, section 3.1).
_EFFECTS = [
    ("interrupted", re.compile(r"interromp|pas de trafic|ligne fermée", re.I)),
    ("not_served", re.compile(r"desservi|ne marquer|station fermée|gare fermée|supprimé|pas assuré", re.I)),
    ("reduced_service", re.compile(r"allég|moins de trains|trains? supprimés?|fréquence", re.I)),
    ("train_held", re.compile(r"stationn", re.I)),
    ("slowed", re.compile(r"vitesse réduite|ralenti|retard", re.I)),
    ("disrupted", re.compile(r"perturb|reprend", re.I)),
    ("diverted", re.compile(r"dévié", re.I)),
    ("access_closed", re.compile(r"accès|sortie|escalier", re.I)),
]
_CAUSES = [
    ("strike", r"grève|mouvement social"),
    ("works", r"travaux|chantier|modernisation|rénovation"),
    ("security", r"colis|bagage|sécurité|police|forces de l['’]ordre|préfecture"),
    ("passenger", r"malaise|voyageur|signal d['’]alarme|personnes? sur les voies|gêne à la fermeture|"
                  r"accident grave de personne"),
    ("weather", r"intempérie|neige|inondation|météo|chaleur|orage|verglas"),
    ("event", r"manifestation|événement|evenement|concert|match"),
    ("external", r"voie publique|accident|circulation"),
    ("technical", r"panne|technique|signalisation|immobilisé|dysfonctionnement|atelier|maintenance"),
    ("operations", r"exploitation|intervalle|manoeuvre|manœuvre|intervention|conditions de desserte|régulation"),
]
_CAUSE_CLAUSE = re.compile(r"(?:en raison|en répercussion|suite|[Mm]otif|[Rr]aison)\s*(?:d[e'’]|:)\s*([^.]{0,120})")
ANCHORS = {"WHOLE_LINE", "FROM", "STATION"}


_SENTENCE_END = re.compile(r"\.\s+[A-ZÀ-ÖØ-Þ]")


def _trim(message: str, start: int, end: int) -> int:
    """End of a segment: before a sentence end inside it ("Chapelle. Reprise"), without final punctuation."""
    cut = _SENTENCE_END.search(message, start, end)
    end = cut.start() if cut else end
    return start + len(message[start:end].rstrip(" .,;:"))


def _segments(message: str) -> list[tuple[int, int, str]]:
    """Segments of every pattern; a match is dropped whole when one of its parts overlaps a segment
    found by an earlier pattern ("Pont de Neuilly vers ..." is not "de Neuilly vers ...")."""
    found: list[tuple[int, int, str]] = []
    for pattern, groups in _PATTERNS:
        for match in pattern.finditer(message):
            parts = []
            for group, label in groups.items():
                if group != "0" and match.group(group) is None:
                    continue
                start, end = match.span(0 if group == "0" else group)
                end = _trim(message, start, end)
                if end > start:
                    parts.append((start, end, label))
            if parts and not any(s < b and a < e for s, e, _ in parts for a, b, _ in found):
                found.extend(parts)
    return sorted(found)


def _sentence(message: str, position: int) -> tuple[int, int]:
    start = max(message.rfind(". ", 0, position), message.rfind(": ", 0, position)) + 1
    end = message.find(". ", position)
    return start, end if end >= 0 else len(message)


def _effect(message: str, position: int, station: bool = False) -> str:
    """The verb of the anchor's clause: the closest one before it in the sentence ("le trafic est
    interrompu entre ..."), else the closest after it ("l'arrêt ... n'est pas desservi"). At equal
    distance, the stronger effect wins. For a station, every wording of the sentence concerns the
    same place, so the strongest one wins (guide, section 3.1: "accès fermés, les trains ne
    marqueront pas l'arrêt" is not_served)."""
    start, end = _sentence(message, position)
    if station:
        sentence = message[start:end]
        return next((effect for effect, pattern in _EFFECTS if pattern.search(sentence)), "disrupted")
    before, after = [], []
    for rank, (effect, pattern) in enumerate(_EFFECTS):
        for match in pattern.finditer(message, start, end):
            if match.start() < position:
                before.append((position - match.end(), rank, effect))
            else:
                after.append((match.start() - position, rank, effect))
    candidates = before or after
    return min(candidates)[2] if candidates else "disrupted"


def _cause(message: str) -> str:
    clauses = " ".join(_CAUSE_CLAUSE.findall(message)) or message
    return next((cause for cause, pattern in _CAUSES if re.search(pattern, clauses, re.I)), "unspecified")


def extract(message: str) -> Annotation:
    spans = []
    for start, end, label in _segments(message):
        effect = _effect(message, start, station=label == "STATION") if label in ANCHORS else None
        spans.append(Span(label=label, text=message[start:end], effect=effect))
    lowered = message.lower()
    days = ("weekdays" if re.search(r"en semaine|la semaine|sauf (?:le )?samedi,? dimanche", lowered)
            else "weekend" if "week-end" in lowered or "weekend" in lowered
            else "all" if "tous les jours" in lowered else "unspecified")
    part = ("evening" if re.search(r"soirée", lowered) else "night" if re.search(r"\bnuits?\b", lowered)
            else "daytime" if "journée" in lowered else "unspecified")
    flags = [flag for flag, pattern in (
        ("except_holidays", r"sauf[^.]*f[êe]tes?|jours? fériés?"),
        ("open_ended", r"nouvel ordre|fin des travaux"),
        ("replacement_bus", r"bus de remplacement|service de bus|bus de substitution"),
        ("crowding_warning", r"affluence"),
    ) if re.search(pattern, lowered)]
    return Annotation(spans=spans, cause=_cause(message), days=days, part_of_day=part, flags=flags)
