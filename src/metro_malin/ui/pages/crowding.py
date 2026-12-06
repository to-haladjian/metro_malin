"""Expected crowding: one station hour by hour, and the whole network at a given hour."""

from datetime import date

import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

from metro_malin.api import services
from metro_malin.api.services import ServiceError
from metro_malin.forecast.crowding import crowding_index, hourly_entries
from metro_malin.ui import state
from metro_malin.ui.components import PARIS_VIEW, _hex_rgb, crowd_legend, crowd_level, station_picker

BLUE = "#257DE0"
REFERENCE = "#5F6B7A"


def hourly_chart(hourly: pd.DataFrame) -> alt.Chart:
    """Crowding index per opening hour, with the station's usual weekday peak (1) as reference."""
    bars = alt.Chart(hourly).mark_bar(color=BLUE, cornerRadiusTopLeft=4, cornerRadiusTopRight=4, width=14).encode(
        x=alt.X("hour:O", title="Heure", axis=alt.Axis(labelAngle=0)),
        y=alt.Y("crowding_index:Q", title="Indice d'affluence"),
        tooltip=[alt.Tooltip("hour:O", title="Heure"), alt.Tooltip("crowding_index:Q", title="Indice", format=".2f"),
                 alt.Tooltip("entries:Q", title="Entrées prévues", format=",.0f")],
    )
    rule = alt.Chart(pd.DataFrame({"y": [1.0]})).mark_rule(color=REFERENCE, strokeDash=[4, 4], strokeWidth=1)
    rule = rule.encode(y="y:Q")
    label = alt.Chart(pd.DataFrame({"y": [1.0], "text": ["pointe habituelle"]})).mark_text(
        align="left", dx=4, dy=-6, color=REFERENCE, fontSize=11).encode(y="y:Q", text="text:N", x=alt.value(0))
    return (bars + rule + label).properties(height=280)


def render() -> None:
    st.title("Affluence prévue")
    res = state.resources()
    if res.forecast is None:
        st.warning("Aucune prévision chargée (lancer `make forecast`).")
        return
    first, last = res.forecast["date"].min().date(), res.forecast["date"].max().date()
    today = state.now().date()
    default_day = min(max(today, first), last)

    station_col, day_col = st.columns([2, 1])
    with station_col:
        zdc_id = station_picker(res, "Station", "Châtelet", "crowd_station")
    day: date = day_col.date_input("Jour", value=default_day, min_value=first, max_value=last, format="DD/MM/YYYY")

    try:
        forecast = services.station_forecast(res, zdc_id, day)
    except ServiceError as exc:
        st.error(str(exc))
        return
    p50, p90, strike = st.columns(3)
    p50.metric("Entrées prévues", f"{forecast.entries_p50:,.0f}".replace(",", " "))
    p90.metric("Jour très chargé (P90)", f"{forecast.entries_p90:,.0f}".replace(",", " "))
    strike.metric("En cas de grève", f"{forecast.entries_if_strike:,.0f}".replace(",", " "))
    hourly = pd.DataFrame([h.model_dump() for h in forecast.hourly if h.hour >= 5 and h.crowding_index is not None])
    if not hourly.empty:
        st.altair_chart(hourly_chart(hourly), width="stretch")
        with st.expander("Voir les valeurs"):
            st.dataframe(hourly.rename(columns={"hour": "Heure", "entries": "Entrées prévues",
                                                "crowding_index": "Indice"}), hide_index=True)

    st.subheader("Tout le réseau à une heure donnée")
    hour = st.slider("Heure", min_value=5, max_value=23, value=8)
    when = pd.Timestamp(day).to_pydatetime().replace(hour=hour)
    index = crowding_index(res.forecast, res.profiles, res.peaks, when)
    entries = hourly_entries(res.forecast, res.profiles, pd.Timestamp(day), hour)
    points = []
    for zdc, name, lon, lat in res.stations[["zdc_id", "name", "lon", "lat"]].itertuples(index=False):
        value = index.get(int(zdc))
        color, level = crowd_level(value)
        detail = "pas de prévision" if value is None else f"indice {value:.2f}, ≈ {entries.get(zdc, 0):,.0f} entrées"
        radius = 60 + 6 * (entries.get(zdc, 0) ** 0.5)
        points.append({"position": [lon, lat], "color": _hex_rgb(color), "radius": radius,
                       "label": f"{name} — {level} ({detail})"})
    layer = pdk.Layer("ScatterplotLayer", points, get_position="position", get_fill_color="color", get_radius="radius",
                      radius_min_pixels=3, stroked=True, get_line_color=[60, 60, 60], line_width_min_pixels=1,
                      pickable=True)
    st.pydeck_chart(pdk.Deck(layers=[layer], initial_view_state=PARIS_VIEW, map_style="light",
                             tooltip={"text": "{label}"}), height=480)
    crowd_legend()
    st.caption("Taille des points : entrées prévues dans l'heure. Prévision à partir des validations (entrées en "
               "station), publiées avec plusieurs mois de retard : c'est une estimation, pas une mesure en direct.")
