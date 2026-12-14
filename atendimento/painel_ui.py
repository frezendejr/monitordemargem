"""Tela do painel de atendimento (Streamlit, pensada para o celular): login, fila, treino e historico.
Nenhuma alteracao de dado acontece aqui: tudo passa por painel_servico (que exige login)."""

from __future__ import annotations

from datetime import datetime, timezone

import streamlit as st

from atendimento import painel_servico as servico
from atendimento import minha_conta, sessao
from atendimento.auth import LoginBloqueado, autenticar, e_admin, pode_atendimento, pode_monitor
from atendimento.config import Config
from atendimento.modelos import CATEGORIAS, LIMITE_CARACTERES
from atendimento.prazo import horas_desde

CHAVE_USUARIO = "usuario_painel"
COOKIE = "atendimento_sessao"
URL_MONITOR = "https://monitordemargem-afepjmvuzhafr7hgpfqzsg.streamlit.app/"  # monitor de margem (outro app)


def _url_monitor() -> str:
    import os

    try:
        return str(st.secrets["MONITOR_URL"]) or URL_MONITOR  # opcional nos Secrets, se o endereco mudar
    except Exception:
        return os.environ.get("MONITOR_URL") or URL_MONITOR
NOME_CANAL = {"shopee": "Shopee", "ml_pergunta": "ML · pergunta pública", "ml_mensagem": "ML · mensagem"}
NOME_STATUS = {"enviada": "Enviada", "enviada_auto": "Enviada (automática)", "descartada": "Descartada", "aprovada": "Aprovada (enviando)"}

_CSS = """<style>
.stButton > button {min-height: 3rem; font-size: 1.05rem;}
textarea {font-size: 1.05rem !important;}
</style>"""


def _rotulo_categoria(cat: str) -> str:
    return cat.replace("_", " ")


def _duracao(horas: float) -> str:
    if horas >= 1:
        return f"{int(horas)} h {int((horas % 1) * 60):02d} min"
    return f"{max(1, int(horas * 60))} min"


def _ha(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        seg = int((datetime.now(timezone.utc) - dt).total_seconds())
    except ValueError:
        return ""
    if seg < 90:
        return "agora há pouco"
    if seg < 3600:
        return f"há {seg // 60} min"
    if seg < 86400:
        return f"há {seg // 3600} h"
    return f"há {seg // 86400} d"


def _tela_login(repo) -> None:
    st.title("Atendimento")
    st.caption("Acesso restrito à equipe. O mesmo usuário e senha valem para o monitor de margem.")
    with st.form("login"):
        usuario = st.text_input("Usuário")
        senha = st.text_input("Senha", type="password")
        lembrar = st.checkbox("Manter conectado neste aparelho por 30 dias", value=True)
        entrar = st.form_submit_button("Entrar", type="primary", use_container_width=True)
    if not entrar:
        return
    try:
        logado = autenticar(repo, usuario, senha)
    except LoginBloqueado as exc:
        st.error(str(exc))
        return
    if not logado:
        st.error("Usuário ou senha incorretos.")
        return
    if not pode_atendimento(logado):
        st.error("Este usuário não tem acesso ao atendimento.")
        return
    st.session_state[CHAVE_USUARIO] = logado
    if lembrar:
        sessao.lembrar_login(st, repo, logado["usuario"], getattr(repo, "key", "") or "")
    else:
        sessao.nao_lembrar(st)
    st.rerun()


_COR_AUTO, _COR_HUMANO, _COR_PENDENTE = "#2ecc71", "#f5a623", "#e5534b"


def _pizza(fatias: list[tuple[str, int, str]], altura: int = 190) -> None:
    """Grafico de pizza (rosca). fatias = (rotulo, valor, cor)."""
    import altair as alt
    import pandas as pd

    df = pd.DataFrame(fatias, columns=["rotulo", "valor", "cor"])
    grafico = (
        alt.Chart(df).mark_arc(innerRadius=40, outerRadius=78)
        .encode(
            theta=alt.Theta("valor:Q", stack=True),
            color=alt.Color("rotulo:N", scale=alt.Scale(domain=list(df["rotulo"]), range=list(df["cor"])),
                            legend=alt.Legend(orient="bottom", title=None, labelFontSize=11, columns=1)),
            tooltip=[alt.Tooltip("rotulo:N", title=""), alt.Tooltip("valor:Q", title="Mensagens")],
        )
        .properties(height=altura)
    )
    st.altair_chart(grafico, use_container_width=True)


def _pct(valor: float | None) -> str:
    return "—" if valor is None else f"{valor * 100:.0f}%".replace(".", ",")


def _indicadores_em_cache(repo, usuario: dict, periodo: str) -> dict:
    guardado = st.session_state.get("_indicadores")
    agora = datetime.now(timezone.utc).timestamp()
    if guardado and guardado[0] == periodo and agora - guardado[1] < 60:
        return guardado[2]
    dados = servico.indicadores(repo, usuario, periodo)
    st.session_state["_indicadores"] = (periodo, agora, dados)
    return dados


def _indicadores(repo, usuario: dict) -> None:
    from atendimento import metricas

    with st.expander("📊 Indicadores", expanded=True):
        periodo = st.session_state.get("ind_periodo", "hoje")
        try:
            dados = _indicadores_em_cache(repo, usuario, periodo)
        except Exception as exc:  # um problema ao calcular nao pode esconder a fila
            st.warning(f"Não consegui calcular os indicadores agora: {exc}")
            return
        st.markdown("**Respondido sozinho pelo agente** (meta: 100%)")
        colunas = st.columns(3)
        for col, a in zip(colunas, dados["autonomia"]):
            with col:
                st.caption(a["rotulo"])
                st.markdown(f"<div style='font-size:1.7rem;font-weight:700;line-height:1.1'>{_pct(a['pct'])}</div>",
                            unsafe_allow_html=True)
                if a["total"]:
                    _pizza([("Sozinho", a["auto"], _COR_AUTO), ("Com gente", a["humano"], _COR_HUMANO)])
                    st.caption(f"{a['auto']} de {a['total']} mensagens")
                else:
                    st.caption("Sem mensagens no período.")
        st.caption("Não conta mensagens descartadas. Pendentes contam como “com gente”.")
        st.divider()
        st.markdown("**Pendências para zerar** (meta: 0%)")
        esq, dir_ = st.columns(2)
        pend = dados["pendencias"]
        with esq:
            if pend["abertas"] + pend["resolvidas"]:
                _pizza([("Pendentes", pend["abertas"], _COR_PENDENTE), ("Resolvidas", pend["resolvidas"], _COR_AUTO)])
            else:
                st.success("Nada pendente nem resolvido no período.")
        with dir_:
            st.markdown(f"<div style='font-size:1.7rem;font-weight:700;line-height:1.1'>{_pct(pend['pct'])}</div>",
                        unsafe_allow_html=True)
            st.caption("pendentes")
            st.write(f"**{pend['abertas']}** na fila · **{pend['resolvidas']}** resolvidas")
            st.radio("Resolvidas em", list(metricas.PERIODOS), format_func=metricas.PERIODOS.get, key="ind_periodo",
                     horizontal=False)


def _fila(repo, usuario: dict, config: Config) -> None:
    aviso = st.session_state.pop("aviso_painel", None)
    if aviso:
        st.success(aviso)
    _indicadores(repo, usuario)
    itens = servico.fila(repo, usuario)
    if not itens:
        st.success("Nada na fila. Tudo respondido.")
        st.button("Atualizar", use_container_width=True)
        return
    pos = st.session_state.get("pular", 0) % len(itens)
    m = itens[pos]
    ctx = m.get("contexto") or {}
    agente = ctx.get("agente") or {}

    st.caption(f"{len(itens)} na fila · mostrando {pos + 1} de {len(itens)}")
    recebida = ctx.get("recebida_em") or m.get("criado_em")
    st.markdown(f"**{NOME_CANAL.get(m['canal'], m['canal'])}** · {m['conta']} · recebida {_ha(recebida)}")
    restam = config.prazo_resposta_horas - (horas_desde(ctx.get("recebida_em")) or 0) if ctx.get("recebida_em") else None
    if restam is not None:
        st.caption(f"Prazo de resposta: {'restam ' + _duracao(restam) if restam > 0 else 'vencido'}")
    if m["status"] == "erro":
        st.error(servico.explicar_erro_envio(m.get("erro"))[0])
    if ctx.get("foto"):
        st.image(ctx["foto"], width=180)
    if ctx.get("produto"):
        st.caption(f"Produto: {ctx['produto']}" + (f" · [ver anúncio]({ctx['link']})" if ctx.get("link") else ""))
    historico = ctx.get("historico") or []
    if historico:
        with st.expander(f"Conversa anterior ({len(historico)})"):
            for h in historico:
                st.markdown(f"**{'Cliente' if h['de'] == 'cliente' else 'Loja'}:** {h['texto']}")
    st.markdown("**Cliente:**")
    st.info(m["texto_cliente"])
    if ctx.get("cliente_enviou_foto"):
        st.caption("O cliente já enviou foto nesta conversa.")

    if m.get("nota_interna"):
        st.warning(f"Nota do agente: {m['nota_interna']}")
    motivos = agente.get("motivos") or []
    if motivos:
        st.caption("Por que está na fila: " + "; ".join(motivos))
    if m.get("confianca") is not None:
        st.caption(f"Confiança do agente: {float(m['confianca']):.0%}")

    limite = LIMITE_CARACTERES[m["canal"]]
    chave_txt = f"txt_{m['id']}"
    rascunho = (m.get("rascunho") or "").strip()

    def _do_zero():
        st.session_state[chave_txt] = ""

    st.markdown("**Sua resposta ao cliente**")
    st.caption("Esta é a sugestão do agente. Pode editar, apagar e escrever a sua: é isto que será enviado "
               "e é com isto que o agente aprende.")
    texto = st.text_area("Resposta que será enviada", value=m.get("resposta_final") or rascunho, height=220,
                         key=chave_txt, label_visibility="collapsed")
    c_cont, c_zero = st.columns([3, 2])
    c_cont.caption(f"{len(texto.strip())}/{limite} caracteres")
    c_zero.button("Apagar e escrever a minha", on_click=_do_zero, key=f"zero_{m['id']}", use_container_width=True)
    for a in servico.avisos_do_texto(texto, m["canal"]):
        st.warning(a)

    atual = m.get("categoria") or m.get("categoria_sugerida") or "outro"
    categoria = st.selectbox("Tipo da pergunta (o agente aprende dentro desta categoria)", CATEGORIAS,
                             index=CATEGORIAS.index(atual) if atual in CATEGORIAS else len(CATEGORIAS) - 1,
                             format_func=_rotulo_categoria, key=f"cat_{m['id']}")
    nivel, aprendizado = servico.situacao_do_aprendizado(m, texto, categoria)
    if nivel in ("editada", "categoria_trocada"):
        st.success("✏️ " + aprendizado)
    elif nivel == "aprovada":
        st.info("✅ " + aprendizado)
    else:
        st.warning("⚠️ " + aprendizado)

    if ctx.get("item_id"):
        with st.expander("Ensinar o agente sobre este produto"):
            st.caption("Escreva o que é verdade sobre este anúncio (ex.: material, forro, cuidados). "
                       "O agente refaz a resposta com isso e usa em todas as próximas perguntas deste anúncio.")
            nota = st.text_area("Informação sobre o produto", height=90, key=f"nota_{m['id']}")
            if st.button("Salvar e refazer a resposta", use_container_width=True, key=f"refaz_{m['id']}"):
                try:
                    servico.ensinar_sobre_produto(repo, usuario, m["id"], nota)
                except (servico.ErroAcao, servico.AcessoNegado) as exc:
                    st.error(str(exc))
                else:
                    st.session_state["aviso_painel"] = "Anotado. A resposta nova aparece na fila em até 2 minutos."
                    st.rerun()

    rotulo = "Enviar minha resposta e ensinar o agente" if nivel in ("editada", "categoria_trocada") else "Aprovar e enviar"
    if st.button(rotulo, type="primary", use_container_width=True, key=f"ok_{m['id']}"):
        try:
            servico.aprovar(repo, usuario, m["id"], texto, categoria)
        except (servico.ErroAcao, servico.AcessoNegado) as exc:
            st.error(str(exc))
        else:
            st.session_state["aviso_painel"] = ("Aprovada. Sai em até 1 minuto e, depois de enviada, o agente guarda a sua resposta como exemplo."
                                                if nivel != "sem_categoria" else "Aprovada. O envio sai em até 1 minuto (sem ensinar o agente: categoria “outro”).")
            st.rerun()
    c1, c2 = st.columns(2)
    if c1.button("Descartar", use_container_width=True, key=f"desc_{m['id']}"):
        try:
            servico.descartar(repo, usuario, m["id"])
        except (servico.ErroAcao, servico.AcessoNegado) as exc:
            st.error(str(exc))
        else:
            st.session_state["aviso_painel"] = "Descartada (nenhuma resposta enviada)."
            st.rerun()
    if c2.button("Pular", use_container_width=True, key=f"pular_{m['id']}"):
        st.session_state["pular"] = pos + 1
        st.rerun()


def _treino(repo, usuario: dict, config: Config) -> None:
    st.caption(f"Uma categoria passa a responder sozinha após {config.min_revisoes} respostas revisadas, "
               f"com {config.taxa_aprovacao:.0%} ou mais enviadas sem nenhuma edição.")
    for linha in servico.resumo_treino(repo, usuario, config):
        with st.container(border=True):
            st.markdown(f"**{_rotulo_categoria(linha['categoria'])}**")
            if not linha["promovivel"]:
                st.caption("Sempre passa por revisão (nunca fica automática).")
                continue
            taxa = "—" if linha["taxa"] is None else f"{linha['taxa']:.0%}"
            st.write(f"Modo: **{'automático' if linha['modo'] == 'auto' else 'revisar'}** · "
                     f"{linha['revisoes']} revisões · {taxa} sem edição")
            if linha["modo"] == "revisar":
                st.progress(min(1.0, linha["revisoes"] / config.min_revisoes),
                            text=f"{linha['revisoes']}/{config.min_revisoes} revisões")
            elif st.button("Voltar para revisar", key=f"rev_{linha['categoria']}", use_container_width=True):
                servico.voltar_para_revisar(repo, usuario, linha["categoria"])
                st.rerun()


def _ensinar(repo, usuario: dict) -> None:
    st.caption("Escreva uma pergunta de cliente e a resposta certa. O agente passa a usar como modelo "
               "(vale mais que qualquer outro exemplo). Nada é enviado a ninguém.")
    sucesso = st.session_state.pop("ensinou_ok", None)
    if sucesso:
        st.success(sucesso)
    versao = st.session_state.get("ensinar_v", 0)
    canal = st.radio("Canal", ["Shopee", "Mercado Livre"], horizontal=True, key=f"ens_canal_{versao}")
    categorias = [c for c in CATEGORIAS if c != "outro"]
    categoria = st.selectbox("Tipo de pergunta", categorias, format_func=_rotulo_categoria, key=f"ens_cat_{versao}")
    pergunta = st.text_area("Pergunta do cliente", height=90, key=f"ens_perg_{versao}")
    resposta = st.text_area("Resposta certa", height=170, key=f"ens_resp_{versao}")
    familia = "shopee" if canal == "Shopee" else "ml"
    limite = LIMITE_CARACTERES["shopee" if familia == "shopee" else "ml_pergunta"]
    st.caption(f"{len(resposta.strip())}/{limite} caracteres")
    for aviso in servico.avisos_do_texto(resposta, "shopee" if familia == "shopee" else "ml_pergunta") if resposta.strip() else []:
        st.warning(aviso)
    if st.button("Ensinar o agente", type="primary", use_container_width=True, key=f"ens_ok_{versao}"):
        try:
            servico.ensinar(repo, usuario, familia, categoria, pergunta, resposta)
        except servico.ErroAcao as exc:
            st.error(str(exc))
        else:
            st.session_state["ensinou_ok"] = "Pronto. O agente já usa esta resposta como modelo."
            st.session_state["ensinar_v"] = versao + 1
            st.rerun()


def _usuarios(repo, usuario: dict) -> None:
    st.caption("Quem entra no atendimento, no monitor de margem e quem administra usuários. "
               "Deixe a senha em branco para mantê-la.")
    aviso = st.session_state.pop("aviso_usuarios", None)
    if aviso:
        st.success(aviso)
    lista = servico.listar_usuarios(repo, usuario)
    for u in lista:
        marcas = [r for r, ok in (("atendimento", u.get("acesso_atendimento", True)), ("monitor", u.get("acesso_monitor")),
                                  ("admin", u.get("admin"))) if ok]
        st.write(f"**{u.get('nome') or u['usuario']}** · `{u['usuario']}` · "
                 + (", ".join(marcas) or "sem acesso") + ("" if u.get("ativo", True) else " · **desativado**"))
    st.divider()
    alvo = st.selectbox("Cadastrar ou editar", ["(novo usuário)"] + [u["usuario"] for u in lista])
    atual = next((u for u in lista if u["usuario"] == alvo), None)
    with st.form(f"form_usuario_{alvo}"):
        login = atual["usuario"] if atual else st.text_input("Login (ex.: maria)")
        if atual:
            st.text_input("Login", value=login, disabled=True)
        nome = st.text_input("Nome", value=(atual or {}).get("nome") or "")
        telefone = st.text_input("WhatsApp para os avisos (DDD + número)", value=(atual or {}).get("telefone") or "")
        senha = st.text_input("Senha" + (" (nova, opcional)" if atual else " (mínimo 8 caracteres)"), type="password")
        c_atend = st.checkbox("Acessa o atendimento", value=(atual or {}).get("acesso_atendimento", True))
        c_monitor = st.checkbox("Acessa o monitor de margem", value=bool((atual or {}).get("acesso_monitor")))
        c_admin = st.checkbox("Administra usuários", value=bool((atual or {}).get("admin")))
        c_ativo = st.checkbox("Ativo", value=(atual or {}).get("ativo", True))
        c_troca = st.checkbox("Exigir que a pessoa crie a própria senha no primeiro acesso (vale quando você define uma senha)", value=True)
        enviado = st.form_submit_button("Salvar", type="primary", use_container_width=True)
    if enviado:
        try:
            st.session_state["aviso_usuarios"] = servico.salvar_usuario(
                repo, usuario, login, nome, senha, telefone, c_atend, c_monitor, c_admin, c_ativo, c_troca)
        except servico.ErroAcao as exc:
            st.error(str(exc))
        else:
            st.rerun()


def _data_br(valor) -> str:
    from atendimento.metricas import quando
    from atendimento.prazo import FUSO_BRASILIA

    dt = quando(valor)
    return dt.astimezone(FUSO_BRASILIA).strftime("%d/%m %H:%M") if dt else "—"


def _automaticas(repo, usuario: dict) -> None:
    from atendimento import metricas

    st.caption("Respostas que o agente enviou sozinho, sem ninguém revisar. Confira se estão boas: "
               "se alguma estiver errada, ensine o certo na aba Ensinar.")
    c1, c2 = st.columns(2)
    periodo = c1.selectbox("Período", ["hoje", "7d", "30d", "tudo"], index=1,
                           format_func=lambda p: metricas.PERIODOS.get(p, "Tudo"), key="auto_periodo")
    canal = c2.selectbox("Canal", [None, "shopee", "ml_pergunta", "ml_mensagem"],
                         format_func=lambda c: "Todos" if c is None else NOME_CANAL[c], key="auto_canal")
    itens = servico.respostas_automaticas(repo, usuario, periodo, canal)
    if not itens:
        st.info("Nenhuma resposta automática neste período.")
        return
    st.write(f"**{len(itens)}** resposta(s) automática(s).")
    for m in itens:
        categoria = _rotulo_categoria(m.get("categoria") or "-")
        with st.expander(f"{_data_br(m.get('criado_em'))} · {NOME_CANAL.get(m['canal'], m['canal'])} · {categoria}"):
            ctx = m.get("contexto") or {}
            if ctx.get("produto"):
                st.caption(f"Produto: {ctx['produto']}" + (f" · [ver anúncio]({ctx['link']})" if ctx.get("link") else ""))
            st.markdown("**Cliente:**")
            st.info(m["texto_cliente"])
            st.markdown("**Resposta enviada pelo agente:**")
            st.success(m.get("resposta_final") or "")
            if m.get("confianca") is not None:
                st.caption(f"Confiança do agente: {float(m['confianca']):.0%}")


def _historico(repo, usuario: dict) -> None:
    itens = servico.historico(repo, usuario, limite=50)
    if not itens:
        st.info("Ainda não há mensagens resolvidas.")
        return
    for m in itens:
        titulo = f"{NOME_STATUS.get(m['status'], m['status'])} · {NOME_CANAL.get(m['canal'], m['canal'])} · {_ha(m.get('criado_em'))}"
        with st.expander(titulo):
            st.markdown("**Cliente:**")
            st.write(m["texto_cliente"])
            if m.get("resposta_final"):
                st.markdown("**Resposta enviada:**")
                st.write(m["resposta_final"])
            por = ((m.get("contexto") or {}).get("agente") or {})
            quem = por.get("aprovado_por") or por.get("descartado_por")
            st.caption(f"Categoria: {_rotulo_categoria(m.get('categoria') or '-')}"
                       + (f" · por {quem}" if quem else "") + (" · editada" if m.get("editada") else ""))


def renderizar(repo, config: Config | None = None) -> None:
    st.set_page_config(page_title="Atendimento", page_icon="💬", layout="centered")
    st.markdown(_CSS, unsafe_allow_html=True)
    segredo = getattr(repo, "key", "") or ""
    if segredo:
        usuario = sessao.abrir_sessao(st, repo, COOKIE, segredo, pode_atendimento, CHAVE_USUARIO)
    else:  # sem a chave de servico (so nos testes) nao ha login que dura
        usuario = st.session_state.get(CHAVE_USUARIO)
    if not usuario:
        _tela_login(repo)
        return
    if segredo:
        minha_conta.exigir_primeiro_acesso(st, repo, usuario, segredo, CHAVE_USUARIO)
        usuario = st.session_state.get(CHAVE_USUARIO, usuario)
    config = config or Config.do_ambiente()
    topo = st.columns([3, 2, 1] if pode_monitor(usuario) else [3, 1])
    topo[0].markdown(f"Olá, **{usuario.get('nome') or usuario['usuario']}**")
    if pode_monitor(usuario):
        topo[1].link_button("📊 Monitor", sessao.url_com_passagem(st, repo, _url_monitor(), usuario["usuario"], segredo),
                            use_container_width=True)
    if topo[-1].button("Sair"):
        st.session_state.pop(CHAVE_USUARIO, None)
        sessao.esquecer_login(st)
        st.rerun()
    if segredo:
        minha_conta.caixa_trocar_senha(st, repo, usuario, segredo)
    telas = ["Fila", "Automáticas", "Ensinar", "Treino", "Histórico"] + (["Usuários"] if e_admin(usuario) else [])
    tela = st.radio("Tela", telas, horizontal=True, label_visibility="collapsed")
    if tela == "Fila":
        _fila(repo, usuario, config)
    elif tela == "Automáticas":
        _automaticas(repo, usuario)
    elif tela == "Ensinar":
        _ensinar(repo, usuario)
    elif tela == "Usuários":
        _usuarios(repo, usuario)
    elif tela == "Treino":
        _treino(repo, usuario, config)
    else:
        _historico(repo, usuario)
