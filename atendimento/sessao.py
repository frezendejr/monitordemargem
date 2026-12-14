"""Login que dura e login unico entre o monitor e o painel de atendimento.

Login que dura: depois de entrar, o navegador guarda um token assinado (30 dias) e os proximos acessos entram sem senha.
O token tem: usuario, validade e uma impressao da senha, tudo assinado (HMAC) com um segredo que so o servidor conhece
(a chave de servico do Supabase). Nao da para forjar nem alterar, e deixa de valer quando a pessoa e desativada, troca a
senha ou clica em Sair. Quem copiar o token de um navegador entra como aquela pessoa ate ele vencer: so use em aparelho
proprio.

Login unico: os dois apps ficam em enderecos diferentes e o navegador nao compartilha cookie entre eles. Por isso o link
"Atendimento"/"Monitor" leva um token de passagem (valido por 5 minutos) que o outro app confere e transforma em login.

O token fica no navegador por um componente (componente_sessao/index.html) que le e grava na mesma origem do app;
o Python tambem tenta o cookie que chega pelo servidor, que e mais rapido quando funciona.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from pathlib import Path
from urllib.parse import unquote

VALIDADE_DIAS = 30
VALIDADE_PASSAGEM_S = 300
_PASTA_COMPONENTE = Path(__file__).parent / "componente_sessao"


# ---------------------------------------------------------------- token

def _chave(segredo: str, finalidade: str) -> bytes:
    return hashlib.sha256((f"{finalidade}-v1|" + segredo).encode("utf-8")).digest()


def _impressao(registro: dict) -> str:
    return hashlib.sha256((registro.get("senha_hash") or "").encode("utf-8")).hexdigest()[:16]


def _assinar(corpo: str, segredo: str, finalidade: str) -> str:
    return hmac.new(_chave(segredo, finalidade), corpo.encode("utf-8"), hashlib.sha256).hexdigest()


def gerar_token(registro: dict, segredo: str, agora: float | None = None, dias: int = VALIDADE_DIAS,
                finalidade: str = "sessao", segundos: int | None = None) -> str:
    """`registro` = linha do usuario COM senha_hash (como repo.obter_usuario devolve).
    `finalidade` separa os tokens: um token de passagem nao vale como login que dura e vice-versa."""
    duracao = segundos if segundos is not None else dias * 86400
    validade = int((agora if agora is not None else time.time()) + duracao)
    corpo = f"{registro['usuario']}|{validade}|{_impressao(registro)}"
    return base64.urlsafe_b64encode(f"{corpo}|{_assinar(corpo, segredo, finalidade)}".encode("utf-8")).decode("ascii")


def validar_token(repo, token: str | None, segredo: str, agora: float | None = None,
                  finalidade: str = "sessao") -> dict | None:
    """Usuario (sem o hash) se o token e autentico, nao venceu, a conta esta ativa e a senha nao mudou; senao None."""
    if not token or not segredo:
        return None
    try:
        usuario, validade, impressao, assinatura = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8").split("|")
        corpo = f"{usuario}|{validade}|{impressao}"
        if not hmac.compare_digest(assinatura, _assinar(corpo, segredo, finalidade)):
            return None
        if int(validade) < (agora if agora is not None else time.time()):
            return None
    except (ValueError, UnicodeError):
        return None
    registro = repo.obter_usuario(usuario)
    if not registro or not registro.get("ativo", True) or not hmac.compare_digest(impressao, _impressao(registro)):
        return None
    return {k: v for k, v in registro.items() if k != "senha_hash"}


# ---------------------------------------------------------------- navegador (Streamlit)

_componente = None


def _sincronizar(nome: str, gravar: str | None, apagar: bool):
    """Renderiza o componente: grava/apaga o token no navegador e devolve {'v': token_lido} (None ate o navegador responder)."""
    global _componente
    if _componente is None:
        import streamlit.components.v1 as components

        _componente = components.declare_component("sessao_navegador", path=str(_PASTA_COMPONENTE))
    return _componente(nome=nome, gravar=gravar, apagar=apagar, dias=VALIDADE_DIAS, key="sessao_navegador", default=None)


def lembrar_login(st, repo, login: str, segredo: str) -> None:
    """Pede para gravar o token neste navegador (acontece na proxima tela) e marca o aparelho como 'lembrado'."""
    registro = repo.obter_usuario(login)
    if registro and segredo:
        st.session_state["gravar_cookie"] = gerar_token(registro, segredo)
    st.session_state["lembrar_neste_aparelho"] = True
    st.session_state.pop("sem_auto_login", None)


def nao_lembrar(st) -> None:
    st.session_state["lembrar_neste_aparelho"] = False
    st.session_state.pop("sem_auto_login", None)


def esquecer_login(st) -> None:
    st.session_state["sem_auto_login"] = True
    st.session_state["apagar_cookie"] = True
    st.session_state["lembrar_neste_aparelho"] = False


def _cookie_do_servidor(st, nome: str) -> str | None:
    try:
        valor = st.context.cookies.get(nome)
    except Exception:
        return None
    return unquote(valor) if valor else None


def abrir_sessao(st, repo, nome_cookie: str, segredo: str, aceita, chave_estado: str) -> dict | None:
    """Tenta entrar sem senha, nesta ordem: link vindo do outro app (?sso=), cookie que chegou ao servidor, token lido pelo
    navegador. Devolve o usuario logado ou None (mostre o formulario). Enquanto o navegador nao responde, mostra
    'Verificando acesso' e para a pagina (com um botao para pular direto para a senha).
    `aceita(usuario)` diz se o usuario pode usar ESTE app."""
    logado = st.session_state.get(chave_estado)

    passagem = st.query_params.get("sso")
    if passagem:
        if not logado:
            for finalidade, lembrar in (("sso1", True), ("sso0", False)):
                u = validar_token(repo, passagem, segredo, finalidade=finalidade)
                if u:
                    break
            if u and aceita(u):
                st.session_state[chave_estado] = logado = u
                st.session_state.pop("sem_auto_login", None)
                if lembrar:
                    lembrar_login(st, repo, u["usuario"], segredo)
                else:
                    nao_lembrar(st)
        try:
            del st.query_params["sso"]
        except Exception:
            pass

    pendente = bool(st.session_state.get("gravar_cookie") or st.session_state.get("apagar_cookie"))
    lido = None
    if pendente or not logado:
        lido = _sincronizar(nome_cookie, st.session_state.pop("gravar_cookie", None), bool(st.session_state.pop("apagar_cookie", None)))
    if logado:
        return logado
    if st.session_state.get("sem_auto_login"):
        return None

    # candidatos: o cookie que chegou ao servidor (mais rapido) e o que o navegador leu (funciona mesmo se o servidor nao recebe cookies)
    candidatos = [c for c in (_cookie_do_servidor(st, nome_cookie), (lido or {}).get("v")) if c]
    for token in dict.fromkeys(candidatos):
        u = validar_token(repo, token, segredo)
        if u and aceita(u):
            st.session_state[chave_estado] = u
            st.session_state["lembrar_neste_aparelho"] = True
            return u
    if lido is None and not candidatos:
        if st.session_state.get("pular_leitura"):
            return None
        st.caption("Verificando acesso…")
        if st.button("Entrar com usuário e senha", key="pular_leitura_btn"):
            st.session_state["pular_leitura"] = True
            st.rerun()
        st.stop()
    return None


def url_com_passagem(st, repo, base: str, login: str, segredo: str) -> str:
    """Endereco do outro app ja com o token de passagem (5 min), para entrar la sem digitar a senha de novo."""
    lembrar = bool(st.session_state.get("lembrar_neste_aparelho"))
    chave = (base, login, lembrar)
    guardado = st.session_state.get("_passagem")
    agora = time.time()
    if guardado and guardado[0] == chave and agora - guardado[1] < VALIDADE_PASSAGEM_S / 2:
        return guardado[2]
    registro = repo.obter_usuario(login) if segredo else None
    if not registro:
        return base
    token = gerar_token(registro, segredo, segundos=VALIDADE_PASSAGEM_S, finalidade="sso1" if lembrar else "sso0")
    url = f"{base}{'&' if '?' in base else '?'}sso={token}"
    st.session_state["_passagem"] = (chave, agora, url)
    return url
