"""Pieces several pages use: station pickers, line badges, crowding scale, route card and map."""

import html

import pandas as pd
import pydeck as pdk
import streamlit as st

from metro_malin.api import schemas
from metro_malin.api.resources import Resources

# Sequential scale for the crowding index, one hue light -> dark (a magnitude, not a status).
# Steps of the project's blue; the label always travels with the colour.
CROWD_STEPS = [
    (0.4, "#D4E6FB", "calme"),
    (0.8, "#8DBBF1", "modéré"),
    (1.1, "#257DE0", "chargé"),
    (float("inf"), "#164E8C", "très chargé"),
]
NEUTRAL = "#9AA3AE"
EFFECTS = {"interrupted": "trafic interrompu", "not_served": "arrêt non desservi", "slowed": "trafic ralenti",
           "disrupted": "trafic perturbé", "train_held": "train arrêté en station", "reduced_service": "trafic allégé"}
PARIS_VIEW = pdk.ViewState(latitude=48.858, longitude=2.345, zoom=11)


def crowd_level(index: float | None) -> tuple[str, str]:
    """(colour, label) of a crowding index; grey "inconnu" when there is no forecast."""
    if index is None:
        return NEUTRAL, "inconnu"
    return next((color, label) for limit, color, label in CROWD_STEPS if index < limit)


def station_labels(res: Resources) -> dict[int, str]:
    """zdc_id -> "Name (lignes 1, 4)", sorted by name, for select boxes."""
    rows = res.stations.sort_values("name")
    return {int(z): f"{n} (lignes {', '.join(str(lines).split('|'))})"
            for z, n, lines in zip(rows["zdc_id"], rows["name"], rows["lines"])}


def station_picker(res: Resources, label: str, default_name: str | None, key: str) -> int:
    labels = station_labels(res)
    ids = list(labels)
    names = res.stations.set_index("zdc_id")["name"]
    index = next((i for i, z in enumerate(ids) if names.get(z) == default_name), 0)
    return st.selectbox(label, ids, index=index, format_func=labels.get, key=key)


def line_color(res: Resources, line: str) -> tuple[str, str]:
    """(background, text) colours of a line, from the GTFS; neutral when unknown."""
    if res.lines is not None:
        row = res.lines[res.lines["line"] == line]
        if not row.empty:
            return row.iloc[0]["color"], row.iloc[0]["text_color"]
    return NEUTRAL, "#FFFFFF"


def line_badge(res: Resources, line: str) -> str:
    background, text = line_color(res, line)
    return (f"<span style='background:{background};color:{text};border-radius:4px;padding:1px 7px;"
            f"font-weight:600;font-size:0.9em'>{html.escape(line)}</span>")


def route_card(res: Resources, route: schemas.RouteOut, rank: int) -> None:
    plural = "s" if route.transfers > 1 else ""
    transfers = "direct" if route.transfers == 0 else f"{route.transfers} correspondance{plural}"
    badges = " ".join(line_badge(res, line) for line in route.lines)
    st.markdown(f"**Option {rank} — {route.total_minutes:.0f} min** · {transfers} · {badges}", unsafe_allow_html=True)
    steps = []
    for leg in route.legs:
        if leg.kind == "ride":
            steps.append(f"{line_badge(res, leg.line)} {html.escape(leg.from_station.name)} → "
                         f"{html.escape(leg.to_station.name)} · {leg.stops} arrêt{'s' if leg.stops > 1 else ''}, "
                         f"{leg.minutes:.0f} min (attente ≈ {leg.wait_minutes:.0f} min)")
        elif leg.from_station.zdc_id == leg.to_station.zdc_id:
            steps.append(f"🚶 Correspondance à {html.escape(leg.from_station.name)}, {leg.minutes:.0f} min")
        else:
            steps.append(f"🚶 À pied de {html.escape(leg.from_station.name)} à "
                         f"{html.escape(leg.to_station.name)}, {leg.minutes:.0f} min")
    st.markdown("<br>".join(steps), unsafe_allow_html=True)
    st.caption(f"Trajet {route.ride_minutes:.0f} min · attente {route.wait_minutes:.0f} min · marche "
               f"{route.walk_minutes:.0f} min · exposition à la foule {route.crowd_exposure:.1f}")


def _hex_rgb(color: str) -> list[int]:
    color = color.lstrip("#")
    return [int(color[i:i + 2], 16) for i in (0, 2, 4)]


def route_map(res: Resources, route: schemas.RouteOut, crowd: dict[int, float]) -> pdk.Deck:
    """The route drawn leg by leg in each line's colour; stations coloured by expected crowding."""
    coords = res.stations.set_index("zdc_id")[["lon", "lat"]]
    names = res.stations.set_index("zdc_id")["name"]
    paths = []
    position = 0
    for leg in route.legs:
        if leg.kind != "ride":
            continue
        start = route.stations.index(leg.from_station.zdc_id, position)
        end = route.stations.index(leg.to_station.zdc_id, start)
        stops = route.stations[start:end + 1]
        paths.append({"path": [coords.loc[z].tolist() for z in stops], "color": _hex_rgb(line_color(res, leg.line)[0]),
                      "label": f"Ligne {leg.line}"})
        position = end
    points = []
    for zdc in route.stations:
        index = crowd.get(zdc)
        color, level = crowd_level(index)
        detail = "pas de prévision" if index is None else f"indice {index:.2f}"
        points.append({"position": coords.loc[zdc].tolist(), "color": _hex_rgb(color),
                       "label": f"{names[zdc]} — {level} ({detail})"})
    layers = [
        pdk.Layer("PathLayer", paths, get_path="path", get_color="color", width_min_pixels=5, pickable=True),
        pdk.Layer("ScatterplotLayer", points, get_position="position", get_fill_color="color",
                  get_line_color=[60, 60, 60], line_width_min_pixels=1, stroked=True,
                  get_radius=70, radius_min_pixels=6, pickable=True),
    ]
    lons = [p["position"][0] for p in points]
    lats = [p["position"][1] for p in points]
    view = pdk.ViewState(latitude=(min(lats) + max(lats)) / 2, longitude=(min(lons) + max(lons)) / 2, zoom=11.5)
    return pdk.Deck(layers=layers, initial_view_state=view, map_style="light", tooltip={"text": "{label}"})


def crowd_legend() -> None:
    cells = " ".join(
        f"<span style='display:inline-block;width:12px;height:12px;background:{color};border-radius:2px;"
        f"vertical-align:middle;border:1px solid #ccc'></span> {label}"
        for _, color, label in CROWD_STEPS
    )
    st.markdown(f"<small>Affluence prévue : {cells} · <i>1 = pointe habituelle d'un jour ouvré dans la "
                f"station</i></small>", unsafe_allow_html=True)


def ai_notice() -> None:
    st.info(
        "Vous échangez avec une **intelligence artificielle** (modèle Gemini de Google, offre gratuite). "
        "Ses réponses s'appuient sur les outils du projet, mais peuvent contenir des erreurs : vérifiez avant de "
        "partir. Vos questions sont transmises à Google, qui peut s'en servir pour améliorer ses produits : "
        "n'y mettez aucune information personnelle.",
        icon="🤖",
    )


def forecast_frame(res: Resources, zdc_id: int) -> pd.DataFrame | None:
    if res.forecast is None:
        return None
    return res.forecast[res.forecast["zdc_id"] == zdc_id]
