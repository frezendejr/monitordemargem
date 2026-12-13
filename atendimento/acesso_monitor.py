"""Login do dashboard de margem (dashboard.py), com os mesmos usuarios do painel de atendimento.

O dashboard mostra margem e custo, entao nem todo usuario do atendimento deve ver. Entra quem tem o acesso
"monitor" (marcado na aba Usuarios do painel de atendimento) ou esta na lista MONITOR_USUARIOS dos Secrets
(separada por virgula; serve de plano B). Sem nenhum dos dois, ninguem entra.
O dashboard usa a chave anonima para ler os dados; esta tela usa a SUPABASE_SERVICE_ROLE_KEY (tambem
nos Secrets) so para conferir usuario e senha.
"""

from __future__ import annotations

import re

from atendimento.auth import LoginBloqueado, autenticar, normalizar_usuario, pode_atendimento, pode_monitor

CHAVE_SESSAO = "usuario_monitor"
COOKIE = "monitor_sessao"
URL_ATENDIMENTO = "https://monitordemargem-e4r9dt2pynua4fgfydhmy9.streamlit.app/"  # painel de atendimento (outro app)


def lista_permitidos(texto: str | None) -> frozenset[str]:
    return frozenset(u for u in (normalizar_usuario(p) for p in re.split(r"[,;\s]+", texto or "")) if u)


def validar_acesso(repo, usuario: str, senha: str, permitidos: frozenset[str], limite=None) -> tuple[dict | None, str | None]:
    """(usuario, None) se pode entrar; (None, mensagem) se nao."""
    try:
        logado = autenticar(repo, usuario, senha, limite)
    except LoginBloqueado as exc:
        return None, str(exc)
    if not logado:
        return None, "Usuário ou senha incorretos."
    if not pode_monitor(logado, permitidos):
        return None, "Este usuário não tem acesso ao monitor de margem."
    return logado, None


def _url_atendimento(config) -> str:
    try:
        return str(config("ATENDIMENTO_URL")) or URL_ATENDIMENTO  # opcional nos Secrets, se o endereco mudar
    except Exception:
        return URL_ATENDIMENTO


def exigir_login(st, config) -> dict:
    """Chame logo depois do set_page_config. So devolve se houver usuario autorizado; senao mostra o login e para a pagina.
    `st` e o modulo streamlit; `config(chave)` le dos Secrets/.env (levanta se faltar)."""
    try:
        url, chave = config("SUPABASE_URL"), config("SUPABASE_SERVICE_ROLE_KEY")
        try:
            permitidos = lista_permitidos(config("MONITOR_USUARIOS"))
        except Exception:  # a lista e opcional: o acesso tambem vem da aba Usuarios
            permitidos = frozenset()
    except (KeyError, Exception):
        st.title("Margem Grupo Amo")
        st.error("O login do monitor ainda não está configurado (falta SUPABASE_SERVICE_ROLE_KEY nos Secrets).")
        st.stop()
    from atendimento import sessao
    from atendimento.repositorio import RepoSupabase

    repo = RepoSupabase(url, chave)
    logado = st.session_state.get(CHAVE_SESSAO)
    if not logado:  # cookie de um acesso anterior neste navegador
        do_cookie = sessao.usuario_do_cookie(st, repo, COOKIE, chave)
        if do_cookie and pode_monitor(do_cookie, permitidos):
            logado = st.session_state[CHAVE_SESSAO] = do_cookie
    if logado and pode_monitor(logado, permitidos):
        token = st.session_state.pop("gravar_cookie", None)
        if token:
            sessao.gravar_cookie(st, COOKIE, token)
        with st.sidebar:
            st.caption(f"Logado: {logado.get('nome') or logado['usuario']}")
            if pode_atendimento(logado):
                st.link_button("💬 Atendimento", _url_atendimento(config), use_container_width=True)
            if st.button("Sair"):
                st.session_state.pop(CHAVE_SESSAO, None)
                sessao.esquecer_login(st)
                st.rerun()
        return logado
    st.session_state.pop(CHAVE_SESSAO, None)
    if st.session_state.pop("apagar_cookie", None):
        sessao.apagar_cookie(st, COOKIE)

    st.title("Margem Grupo Amo")
    st.caption("Acesso restrito.")
    with st.form("login_monitor"):
        usuario = st.text_input("Usuário")
        senha = st.text_input("Senha", type="password")
        lembrar = st.checkbox("Manter conectado neste aparelho por 30 dias", value=True)
        entrar = st.form_submit_button("Entrar", type="primary")
    if entrar:
        logado, erro = validar_acesso(repo, usuario, senha, permitidos)
        if erro:
            st.error(erro)
        else:
            st.session_state[CHAVE_SESSAO] = logado
            if lembrar:
                sessao.lembrar_login(st, repo, logado["usuario"], chave)
            st.rerun()
    st.stop()
