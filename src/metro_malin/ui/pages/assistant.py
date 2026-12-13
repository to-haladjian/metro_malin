"""Chat with the assistant, with the AI notice and the tools it used."""

import streamlit as st

from metro_malin.agent.agent import AgentDeps, ask
from metro_malin.linking import StationLinker
from metro_malin.ui import state
from metro_malin.ui.components import ai_notice, line_badge

EXAMPLES = ["Comment aller de Châtelet à Gare de Lyon ?", "Est-ce que Châtelet sera bondé samedi à 15h ?",
            "Il y a des perturbations sur le métro en ce moment ?"]


def _show(res, answer: dict) -> None:
    st.markdown(answer["advice"]["answer"])
    route = answer["advice"].get("route")
    if route:
        badges = " ".join(line_badge(res, line) for line in route["lines"])
        st.markdown(f"{badges} · {route['total_minutes']:.0f} min · {route['transfers']} correspondance(s)",
                    unsafe_allow_html=True)
    for caveat in answer["advice"].get("caveats", []):
        st.caption(f"⚠️ {caveat}")
    if answer.get("tool_calls"):
        with st.expander("Outils utilisés"):
            for call in answer["tool_calls"]:
                st.code(f"{call['name']}({call['args']})", language=None)


def render() -> None:
    st.title("Assistant")
    ai_notice()
    agent = state.assistant()
    if agent is None:
        st.warning("L'assistant n'est pas configuré : il faut une clé GEMINI_API_KEY "
                   "(offre gratuite de Google AI Studio).")
        return
    res = state.resources()
    history = st.session_state.setdefault("chat", [])
    for message in history:
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.markdown(message["text"])
            else:
                _show(res, message["answer"])

    asked = sum(1 for m in history if m["role"] == "user")
    if asked >= state.QUESTIONS_PER_SESSION:
        st.info(f"Limite de {state.QUESTIONS_PER_SESSION} questions par session atteinte (quota gratuit du modèle).")
        return
    if not history:
        st.caption("Exemples : " + " · ".join(f"« {e} »" for e in EXAMPLES))
    question = st.chat_input("Votre question sur le métro parisien")
    if not question:
        return
    history.append({"role": "user", "text": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Je consulte le réseau… (jusqu'à deux minutes si les modèles gratuits sont saturés)"):
            deps = AgentDeps(res, StationLinker(res.stations), now=state.now)
            try:
                answer = ask(agent, deps, question).model_dump(mode="json")
            except Exception as exc:  # noqa: BLE001 - the provider may be down or out of quota
                from metro_malin.agent.models import retryable

                if retryable(exc):
                    st.error("Les modèles gratuits de Google sont saturés en ce moment (forte demande). Réessayez "
                             "dans quelques minutes : les autres pages restent disponibles.")
                else:
                    st.error(f"L'assistant est indisponible pour le moment ({type(exc).__name__}). "
                             "Réessayez plus tard.")
                history.pop()
                return
        _show(res, answer)
    history.append({"role": "assistant", "answer": answer})
