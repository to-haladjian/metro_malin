"""Traffic messages currently published, next to what the system understood from them."""

import streamlit as st

from metro_malin.api import services
from metro_malin.api.services import ServiceError
from metro_malin.ui import state
from metro_malin.ui.components import EFFECTS, line_badge

SCOPES = {"whole_line": "toute la ligne", "segment": "tronçon", "station": "station"}


def render() -> None:
    st.title("Perturbations en cours")
    res = state.resources()
    now = state.now()
    try:
        live = services.live_disruptions(res, now, now)
    except ServiceError:
        st.warning("Le flux des perturbations n'est pas configuré (DATABASE_URL).")
        return
    st.caption(f"Messages info trafic publiés au {now:%d/%m/%Y à %H:%M}, relevés toutes les 15 minutes.")
    if not live.disruptions:
        st.success("Aucune perturbation publiée sur le métro en ce moment.", icon="✅")
    for item in sorted(live.disruptions, key=lambda d: (len(d.line), d.line)):
        where = " – ".join(s.name for s in item.stations) or "toute la ligne"
        st.markdown(f"{line_badge(res, item.line)} **{EFFECTS.get(item.effect, item.effect)}** · {where}",
                    unsafe_allow_html=True)
        with st.expander("Message et lecture"):
            text, understood = st.columns(2)
            with text:
                st.markdown("**Message publié**")
                st.write(item.message or "—")
            with understood:
                st.markdown("**Ce que le système en retient**")
                st.markdown(f"- Ligne : {item.line}\n- Effet : {EFFECTS.get(item.effect, item.effect)}\n"
                            f"- Portée : {SCOPES.get(item.scope, item.scope)}\n- Stations : {where}\n"
                            f"- Catégorie PRIM : {(item.cause or '—').lower()}")
    if live.not_placed:
        st.caption(f"{live.not_placed} message(s) sans effet sur la circulation (information) ne sont pas affichés.")
    st.caption("Lecture actuelle : champs structurés des messages (quais concernés, libellé court). L'extraction "
               "depuis le texte (période, cause, bus de remplacement) est en cours d'évaluation.")
