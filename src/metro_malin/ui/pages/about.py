"""Sources, method, measured performance and limits, with figures read from the committed reports."""

import json
from pathlib import Path

import streamlit as st

from metro_malin.config import PROJECT_ROOT

REPORTS = PROJECT_ROOT / "reports"


def _load(name: str) -> dict | None:
    path: Path = REPORTS / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{100 * value:.1f} %".replace(".", ",")


def render() -> None:
    st.title("À propos")
    st.markdown(
        "**Métro Malin** prévoit l'affluence des stations du métro parisien, calcule des itinéraires qui tiennent "
        "compte des perturbations et de la foule, et les explique grâce à un assistant. Projet réalisé uniquement "
        "avec des données ouvertes et des services gratuits."
    )

    st.subheader("Performances mesurées")
    forecast, replay = _load("forecast_evaluation.json"), _load("route_replay.json")
    agent = _load("agent_evaluation.json")
    if forecast:
        test = forecast["test"]["segments"]["all"]
        st.markdown(
            f"- **Prévision d'affluence** (6 à 12 mois à l'avance, 1er semestre 2026) : erreur WAPE "
            f"{_pct(test['p50']['wape'])}, contre {_pct(test['same_period_last_year']['wape'])} pour « comme l'an "
            "dernier ». Le modèle gagne nettement les dimanches, fériés, à Noël et sur les stations récentes ; il "
            "perd sur les jours ordinaires, car la croissance du réseau a ralenti en 2026."
        )
    if replay:
        overall = replay["overall"]
        quiet = overall["crowd_aversion"].get("1", {})
        st.markdown(
            f"- **Itinéraires** (rejeu de {overall['disruptions']} perturbations réelles, "
            f"{overall['trips']} trajets) : "
            f"{_pct(overall['ignore_cut_share'])} des itinéraires habituels sont coupés par la perturbation ; "
            f"l'itinéraire « moins de foule » évite {_pct(quiet.get('exposure_avoided'))} de l'exposition à la foule "
            "sans allonger le trajet en moyenne."
        )
    if agent:
        summary = agent["summary"]
        low, high = summary["pass_rate"]["ci95"]
        st.markdown(
            f"- **Assistant** ({summary['cases']} questions de test) : {_pct(summary['pass_rate']['value'])} de "
            f"réponses conformes (IC 95 % : {_pct(low)} – {_pct(high)}), aucun refus à tort, chiffres vérifiés "
            "contre les résultats des outils."
        )

    st.subheader("Limites")
    st.markdown(
        "- L'affluence est **prévue à partir des entrées en station** (validations), publiées avec plusieurs mois "
        "de retard : ce n'est ni la charge à bord, ni une mesure en direct.\n"
        "- Le graphe ne couvre que le **métro** : quand une perturbation coupe une station, le RER ou le bus "
        "peuvent être la seule solution, et l'application le dit sans les calculer.\n"
        "- Les effets des perturbations sur les temps (ralentissement × 1,5, etc.) sont des **hypothèses**.\n"
        "- L'assistant est une **IA** : il peut se tromper, et vos questions sont envoyées à Google."
    )

    st.subheader("Sources et licences")
    st.markdown(
        "- Validations, référentiel des arrêts, GTFS : © Île-de-France Mobilités, données ouvertes (ODbL, Licence "
        "Ouverte). Les prévisions affichées sont une base dérivée des validations.\n"
        "- Messages info trafic : API PRIM d'Île-de-France Mobilités.\n"
        "- Météo : Open-Meteo (CC BY 4.0). Vacances scolaires : data.education.gouv.fr (Licence Ouverte).\n"
        "- Fond de carte : © CARTO, © contributeurs OpenStreetMap."
    )
