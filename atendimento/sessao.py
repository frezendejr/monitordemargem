"""Login que dura: depois de entrar, o navegador guarda um cookie assinado e os proximos acessos (por 30 dias)
entram sem pedir a senha.

O cookie guarda so: usuario, validade e uma impressao da senha, tudo assinado (HMAC) com um segredo que so o
servidor conhece (a chave de servico do Supabase). Nao da para forjar nem alterar. Ele deixa de valer quando
a pessoa e desativada, troca a senha ou clica em Sair. Quem copiar o cookie de um navegador entra como aquela pessoa
ate ele vencer; por isso so use em computador e celular proprios.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

VALIDADE_DIAS = 30


def _chave(segredo: str) -> bytes:
    return hashlib.sha256(("sessao-v1|" + segredo).encode("utf-8")).digest()


def _impressao(registro: dict) -> str:
    return hashlib.sha256((registro.get("senha_hash") or "").encode("utf-8")).hexdigest()[:16]


def _assinar(corpo: str, segredo: str) -> str:
    return hmac.new(_chave(segredo), corpo.encode("utf-8"), hashlib.sha256).hexdigest()


def gerar_token(registro: dict, segredo: str, agora: float | None = None, dias: int = VALIDADE_DIAS) -> str:
    """`registro` = linha do usuario COM senha_hash (como repo.obter_usuario devolve)."""
    validade = int((agora if agora is not None else time.time()) + dias * 86400)
    corpo = f"{registro['usuario']}|{validade}|{_impressao(registro)}"
    return base64.urlsafe_b64encode(f"{corpo}|{_assinar(corpo, segredo)}".encode("utf-8")).decode("ascii")


def validar_token(repo, token: str | None, segredo: str, agora: float | None = None) -> dict | None:
    """Usuario (sem o hash) se o token e autentico, nao venceu, a conta esta ativa e a senha nao mudou; senao None."""
    if not token or not segredo:
        return None
    try:
        usuario, validade, impressao, assinatura = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8").split("|")
        corpo = f"{usuario}|{validade}|{impressao}"
        if not hmac.compare_digest(assinatura, _assinar(corpo, segredo)):
            return None
        if int(validade) < (agora if agora is not None else time.time()):
            return None
    except (ValueError, UnicodeError):
        return None
    registro = repo.obter_usuario(usuario)
    if not registro or not registro.get("ativo", True) or not hmac.compare_digest(impressao, _impressao(registro)):
        return None
    return {k: v for k, v in registro.items() if k != "senha_hash"}


# ---------------------------------------------------------------- Streamlit

def _executar_js(st, codigo: str) -> None:
    import streamlit.components.v1 as components

    components.html(f"<script>{codigo}</script>", height=0)


def gravar_cookie(st, nome: str, token: str, dias: int = VALIDADE_DIAS) -> None:
    _executar_js(st, (
        f"window.parent.document.cookie = {json.dumps(nome)} + '=' + {json.dumps(token)} + "
        f"'; max-age={dias * 86400}; path=/; SameSite=Lax; Secure';"
    ))


def apagar_cookie(st, nome: str) -> None:
    _executar_js(st, f"window.parent.document.cookie = {json.dumps(nome)} + '=; max-age=0; path=/; SameSite=Lax; Secure';")


def usuario_do_cookie(st, repo, nome: str, segredo: str) -> dict | None:
    """Usuario do cookie deste navegador, ou None (inclusive logo depois de clicar em Sair)."""
    if st.session_state.get("sem_auto_login"):
        return None
    try:
        token = st.context.cookies.get(nome)
    except Exception:
        return None
    return validar_token(repo, token, segredo)


def lembrar_login(st, repo, login: str, segredo: str) -> None:
    """Marca para gravar o cookie na proxima tela (o componente precisa aparecer na tela para rodar)."""
    registro = repo.obter_usuario(login)
    if registro and segredo:
        st.session_state["gravar_cookie"] = gerar_token(registro, segredo)
    st.session_state.pop("sem_auto_login", None)


def esquecer_login(st) -> None:
    st.session_state["sem_auto_login"] = True
    st.session_state["apagar_cookie"] = True
