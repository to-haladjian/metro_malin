"""Entry point of the Streamlit interface: `make app` locally, or this file on Streamlit Community Cloud."""

import streamlit as st

from metro_malin.ui.pages import about, assistant, crowding, disruptions, route

st.set_page_config(page_title="Métro Malin", page_icon="🚇", layout="wide")

navigation = st.navigation([
    st.Page(route.render, title="Itinéraire", icon="🧭", url_path="itineraire", default=True),
    st.Page(crowding.render, title="Affluence", icon="👥", url_path="affluence"),
    st.Page(disruptions.render, title="Perturbations", icon="⚠️", url_path="perturbations"),
    st.Page(assistant.render, title="Assistant", icon="🤖", url_path="assistant"),
    st.Page(about.render, title="À propos", icon="ℹ️", url_path="a-propos"),
])
navigation.run()
