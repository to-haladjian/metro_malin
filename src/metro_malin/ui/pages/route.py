"""Route planner: the same routing as the API, with crowding and disruptions."""

from datetime import datetime, timedelta

import streamlit as st

from metro_malin.api import schemas, services
from metro_malin.api.services import ServiceError
from metro_malin.forecast.crowding import crowding_index
from metro_malin.ui import state
from metro_malin.ui.components import EFFECTS, crowd_legend, route_card, route_map, station_picker

TOLERANCE = {"Le plus rapide": 0.0, "Un peu moins de foule": 1.0, "Moins de foule": 2.0, "J'évite la foule": 4.0}
SCENARIOS = {"Jour ordinaire": "p50", "Jour très chargé": "p90", "Grève annoncée": "p50_strike"}


def render() -> None:
    st.title("Itinéraire")
    res = state.resources()
    current = state.now()

    with st.form("route"):
        left, right = st.columns(2)
        with left:
            origin = station_picker(res, "Départ", "Saint-Denis - Université", "origin")
        with right:
            destination = station_picker(res, "Arrivée", "Gare Montparnasse", "destination")
        when_day, when_time, tolerance_col = st.columns([1, 1, 2])
        rounded = (current + timedelta(minutes=5 - current.minute % 5)).replace(second=0, microsecond=0)
        day = when_day.date_input("Jour", value=rounded.date(), format="DD/MM/YYYY")
        hour = when_time.time_input("Heure de départ", value=rounded.time(), step=300)
        tolerance = tolerance_col.select_slider("Tolérance à la foule", options=list(TOLERANCE), value="Le plus rapide")
        scenario_col, live_col = st.columns([2, 2])
        scenario = scenario_col.radio("Affluence", list(SCENARIOS), horizontal=True)
        live = live_col.checkbox("Tenir compte des perturbations publiées", value=res.feed is not None,
                                 disabled=res.feed is None,
                                 help=None if res.feed else "Flux des perturbations non configuré")
        submitted = st.form_submit_button("Calculer l'itinéraire", type="primary")

    if not submitted:
        crowd_legend()
        return

    depart = datetime.combine(day, hour)
    body = schemas.RouteRequest(origin=origin, destination=destination, depart_at=depart,
                                crowd_aversion=TOLERANCE[tolerance], crowd_scenario=SCENARIOS[scenario],
                                live_disruptions=live, k=3)
    try:
        response = services.plan_routes(res, body, current)
    except ServiceError as exc:
        st.error(str(exc))
        return

    for disruption in response.disruptions_applied:
        where = " – ".join(s.name for s in disruption.stations) or "toute la ligne"
        effect = EFFECTS.get(disruption.effect, disruption.effect)
        st.warning(f"Perturbation prise en compte : ligne {disruption.line}, {effect} ({where}).", icon="⚠️")
    if not response.crowding.used:
        st.caption(f"Affluence non prise en compte : {response.crowding.reason}.")
    if not response.routes:
        st.error("Aucun itinéraire en métro à cette heure : service fermé ou station coupée par une perturbation. "
                 "Le RER ou le bus peuvent prendre le relais.")
        return

    crowd = {}
    if response.crowding.used:
        crowd = crowding_index(res.forecast, res.profiles, res.peaks, response.depart_at, body.crowd_scenario)
    tabs = st.tabs([f"Option {i} · {r.total_minutes:.0f} min" for i, r in enumerate(response.routes, 1)])
    for i, (tab, route) in enumerate(zip(tabs, response.routes), 1):
        with tab:
            route_card(res, route, i)
            st.pydeck_chart(route_map(res, route, crowd), height=420)
    crowd_legend()
    st.caption("Temps estimés à partir des horaires théoriques (GTFS) ; affluence prévue à partir des entrées en "
               "station, pas de la charge à bord.")
