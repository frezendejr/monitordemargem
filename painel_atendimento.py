"""Painel de atendimento (app Streamlit separado do dashboard de margem).

No Streamlit Cloud, criar um segundo app apontando para ESTE arquivo e cadastrar em Secrets:
    SUPABASE_URL = "https://<projeto>.supabase.co"
    SUPABASE_SERVICE_ROLE_KEY = "<chave service role>"
O painel so APROVA respostas; o envio aos marketplaces e feito pelo robo na VM (atendimento/agente.py).
"""

import os

import streamlit as st

from atendimento.config import Config
from atendimento.painel_ui import renderizar
from atendimento.repositorio import RepoSupabase


def _segredo(nome: str) -> str | None:
    try:
        return st.secrets[nome]
    except Exception:
        return os.environ.get(nome)


@st.cache_resource
def _repo(url: str, chave: str) -> RepoSupabase:
    return RepoSupabase(url=url, key=chave)


url, chave = _segredo("SUPABASE_URL"), _segredo("SUPABASE_SERVICE_ROLE_KEY")
if not url or not chave:
    st.set_page_config(page_title="Atendimento")
    st.error("Painel sem configuracao: faltam SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY nos Secrets do app.")
    st.stop()

renderizar(_repo(url, chave), Config.do_ambiente())
