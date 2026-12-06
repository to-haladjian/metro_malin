"""What every page shares: tables loaded once per process, the clock, and the assistant.

On Streamlit Community Cloud, keys come from the app's secrets (`.streamlit/secrets.toml`
locally); they are copied into the environment so the rest of the code reads them as usual.
"""

import os
from collections.abc import Callable
from datetime import datetime

import streamlit as st

from metro_malin.api.resources import Resources, load_resources
from metro_malin.api.services import PARIS

SECRET_NAMES = ("GEMINI_API_KEY", "MISTRAL_API_KEY", "AGENT_MODEL", "DATABASE_URL")
# Questions one browser session may ask the assistant: each uses the provider's free daily quota.
QUESTIONS_PER_SESSION = 10

# Replaced in tests to run the pages on a toy network at a fixed time.
loader: Callable[[], Resources] = load_resources
clock: Callable[[], datetime] = lambda: datetime.now(PARIS)  # noqa: E731


def import_secrets() -> None:
    """Copy Streamlit secrets into the environment (no secrets file is fine)."""
    try:
        secrets = dict(st.secrets)
    except Exception:  # noqa: BLE001 - Streamlit raises various errors when there is no secrets file
        return
    for name in SECRET_NAMES:
        if name in secrets and not os.environ.get(name):
            os.environ[name] = str(secrets[name])


@st.cache_resource(show_spinner="Chargement du réseau et de la prévision…")
def _cached_resources() -> Resources:
    import_secrets()
    return loader()


def resources() -> Resources:
    return _cached_resources()


def now() -> datetime:
    return clock()


@st.cache_resource(show_spinner=False)
def assistant():
    """The agent, or None when no model key is configured."""
    from metro_malin.agent.agent import build_agent
    from metro_malin.agent.models import agent_model
    from metro_malin.config import MissingSettingError

    import_secrets()
    try:
        return build_agent(agent_model())
    except MissingSettingError:
        return None
