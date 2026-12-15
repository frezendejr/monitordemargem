"""Tela do painel de atendimento (Streamlit, pensada para o celular): login, fila, treino e historico.
Nenhuma alteracao de dado acontece aqui: tudo passa por painel_servico (que exige login)."""

from __future__ import annotations

import html
from datetime import datetime, timezone

import streamlit as st

from atendimento import painel_servico as servico
from atendimento import minha_conta, sessao
from atendimento.auth import LoginBloqueado, autenticar, e_admin, pode_atendimento, pode_monitor
from atendimento.config import Config
from atendimento.modelos import CATEGORIAS, LIMITE_CARACTERES, categorias_do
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
NOME_CANAL = {"shopee": "Shopee", "ml_pergunta": "Mercado Livre · pergunta pública", "ml_mensagem": "Mercado Livre · mensagem pós-venda"}
NOME_STATUS = {"enviada": "Respondida por uma pessoa", "enviada_auto": "Respondida pelo agente sozinho",
               "descartada": "Descartada (sem resposta)", "aprovada": "Aprovada, enviando"}
ROTULO_CATEGORIA = {
    "pre_venda_medida": "Dúvida sobre medidas",
    "pre_venda_numeracao": "Dúvida sobre numeração",
    "pre_venda_material": "Dúvida sobre material",
    "pre_venda_outros": "Outra dúvida antes da compra",
    "entrega_prazo": "Entrega e rastreio",
    "dano_transporte": "Chegou danificado",
    "defeito_produto": "Defeito no produto",
    "item_errado_troca": "Item errado ou troca",
    "cancelamento_reembolso": "Cancelamento e reembolso",
    "agradecimento": "Agradecimento",
    "sem_conteudo": "Mensagem pronta do app (sem pergunta)",
    "outro": "Outro assunto (sempre revisar)",
}
TELAS = ["Responder", "Agente sozinho", "Ensinar", "Autonomia", "Histórico"]

_CSS = """<style>
.stButton > button {min-height: 3rem; font-size: 1.05rem;}
textarea {font-size: 1.05rem !important;}
.faixa {border-radius: 12px; padding: 14px 16px; margin: 4px 0 14px 0; border-left: 8px solid;}
.faixa .n {font-size: 2.4rem; font-weight: 800; line-height: 1;}
.faixa .t {font-size: 1.1rem; font-weight: 600;}
.faixa .s {font-size: .9rem; opacity: .85; margin-top: 4px;}
.faixa.alerta {background: rgba(229,83,75,.14); border-color: #e5534b;}
.faixa.ok {background: rgba(46,204,113,.14); border-color: #2ecc71;}
.msg-cliente {font-size: 1.2rem; line-height: 1.45; padding: 12px 14px; border-radius: 12px; background: rgba(80,140,255,.14);
  border-left: 6px solid #508cff; margin: 6px 0 10px 0; white-space: pre-wrap;}
.chip {display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: .85rem; font-weight: 600; margin-right: 6px;}
.chip.canal {background: rgba(255,255,255,.12);} .chip.urgente {background: rgba(229,83,75,.25); color: #ff8a82;}
.chip.prazo {background: rgba(245,166,35,.2); color: #f5a623;}
</style>"""


def _sincronizar_assuntos(repo) -> tuple[str, ...]:
    """Assuntos atuais (fixos + criados pela equipe); guarda os nomes dos novos para as telas."""
    try:
        for e in repo.listar_categorias_extras():
            ROTULO_CATEGORIA[e["categoria"]] = e["rotulo"]
    except Exception:
        pass
    return categorias_do(repo)


def _novo_assunto(repo, usuario: dict, chave_selecao: str, chave: str) -> None:
    """Pequeno formulario para criar um assunto novo; ao criar, ele ja fica escolhido na lista `chave_selecao`."""
    with st.expander("➕ Criar um assunto novo"):
        nome = st.text_input("Nome do assunto (ex.: Cancelamento de pedido)", max_chars=40, key=f"novo_nome_{chave}")

        def _criar():
            try:
                codigo = servico.criar_categoria(repo, usuario, st.session_state.get(f"novo_nome_{chave}", ""))
            except servico.ErroAcao as exc:
                st.session_state[f"novo_erro_{chave}"] = str(exc)
                return
            st.session_state.pop(f"novo_erro_{chave}", None)
            ROTULO_CATEGORIA[codigo] = " ".join(st.session_state[f"novo_nome_{chave}"].split())
            st.session_state[chave_selecao] = codigo
            st.session_state[f"novo_nome_{chave}"] = ""

        st.button("Criar e escolher este assunto", on_click=_criar, key=f"novo_ok_{chave}", disabled=not nome.strip())
        if st.session_state.get(f"novo_erro_{chave}"):
            st.error(st.session_state[f"novo_erro_{chave}"])
        st.caption("O agente passa a usar este assunto e aprende dentro dele. Começa sempre em \"revisar\".")


def _rotulo_categoria(cat: str) -> str:
    return ROTULO_CATEGORIA.get(cat, cat.replace("_", " "))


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


def _rosca(fatias: list[tuple[str, int, str]], centro: str, altura: int = 150) -> None:
    """Grafico de pizza (rosca) com o numero no meio. fatias = (rotulo, valor, cor)."""
    import altair as alt
    import pandas as pd

    df = pd.DataFrame(fatias, columns=["rotulo", "valor", "cor"])
    arco = (
        alt.Chart(df).mark_arc(innerRadius=44, outerRadius=68, stroke="#0e1117", strokeWidth=2)
        .encode(
            theta=alt.Theta("valor:Q", stack=True),
            color=alt.Color("rotulo:N", scale=alt.Scale(domain=list(df["rotulo"]), range=list(df["cor"])), legend=None),
            tooltip=[alt.Tooltip("rotulo:N", title=""), alt.Tooltip("valor:Q", title="Mensagens")],
        )
    )
    texto = (
        alt.Chart(pd.DataFrame({"t": [centro]})).mark_text(fontSize=24, fontWeight="bold", color="#e6e6e6").encode(text="t:N")
    )
    st.altair_chart((arco + texto).properties(height=altura), use_container_width=True)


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

    with st.expander("📊 Como o agente está indo", expanded=True):
        periodo = st.session_state.get("ind_periodo", "hoje")
        try:
            dados = _indicadores_em_cache(repo, usuario, periodo)
        except Exception as exc:  # um problema ao calcular nao pode esconder a fila
            st.warning(f"Não consegui calcular os indicadores agora: {exc}")
            return
        st.markdown("#### 🤖 Quanto o agente responde sozinho")
        st.caption("Das mensagens que chegaram, quantas o agente respondeu sem ninguém aprovar. **A meta é 100%.** "
                   "Mensagens descartadas não entram na conta.")
        colunas = st.columns(3)
        for col, a in zip(colunas, dados["autonomia"]):
            with col:
                st.markdown(f"**{a['rotulo']}**")
                if a["total"]:
                    _rosca([("Agente sozinho", a["auto"], _COR_AUTO), ("Precisou de uma pessoa", a["humano"], _COR_HUMANO)],
                           _pct(a["pct"]))
                    st.caption(f"🟢 {a['auto']} sozinho  \n🟠 {a['humano']} com uma pessoa")
                else:
                    st.caption("Nenhuma mensagem neste período.")
        st.divider()
        st.markdown("#### 📥 Falta responder")
        st.caption("Mensagens esperando resposta agora, contra as já resolvidas no período. **A meta é zerar as pendentes.**")
        pend = dados["pendencias"]
        esq, dir_ = st.columns([3, 2])
        with esq:
            if pend["abertas"] + pend["resolvidas"]:
                _rosca([("Esperando resposta", pend["abertas"], _COR_PENDENTE), ("Já resolvidas", pend["resolvidas"], _COR_AUTO)],
                       str(pend["abertas"]), altura=170)
                st.caption(f"🔴 {pend['abertas']} esperando resposta ({_pct(pend['pct'])})  \n🟢 {pend['resolvidas']} já resolvidas")
            else:
                st.success("Nada esperando nem resolvido neste período.")
        with dir_:
            st.radio("Contar resolvidas de", list(metricas.PERIODOS), format_func=metricas.PERIODOS.get, key="ind_periodo")


def _faixa_da_fila(itens: list[dict], config: Config, dados: dict | None) -> None:
    """Faixa grande no topo: quantas conversas esperam resposta e qual vence primeiro."""
    if not itens:
        st.markdown('<div class="faixa ok"><div class="t">🎉 Nenhuma mensagem esperando resposta</div></div>', unsafe_allow_html=True)
        return
    restas = [config.prazo_resposta_horas - h for m in itens
              if (h := horas_desde((m.get("contexto") or {}).get("recebida_em"))) is not None]
    urgente = ""
    if restas:
        menor = min(restas)
        urgente = "Uma já passou do prazo de resposta." if menor <= 0 else f"A mais urgente vence em {_duracao(menor)}."
    resumo = ""
    if dados:
        resumo = " · ".join(f"{a['rotulo']}: {_pct(a['pct'])}" for a in dados["autonomia"])
        resumo = f"<div class='s'>🤖 O agente respondeu sozinho — {resumo}</div>"
    palavra = "conversa esperando" if len(itens) == 1 else "conversas esperando"
    st.markdown(f'<div class="faixa alerta"><div class="n">{len(itens)}</div><div class="t">{palavra} a sua resposta</div>'
                f'<div class="s">{urgente}</div>{resumo}</div>', unsafe_allow_html=True)


def _treino_discreto(repo, usuario: dict, config: Config) -> None:
    """Uma linha pequena e uma barra fina: quanto do treino do agente ja foi feito. Menos destaque que a fila."""
    try:
        e = servico.evolucao_treino(repo, usuario, config)
    except Exception:
        return
    if not e["total"]:
        return
    prox = e["proximo"]
    texto = f"🎓 Treino do agente: **{e['progresso']:.0%}** · {e['autonomos']} de {e['total']} assuntos já respondem sozinhos"
    if prox:
        texto += f" · próximo: {_rotulo_categoria(prox['categoria'])} ({prox['revisoes']} de {e['minimo']} revisões)"
    st.progress(min(max(e["progresso"], 0.0), 1.0))
    st.caption(texto)


def _motivo_legivel(motivo: str) -> str:
    """Os motivos que o robo grava, em linguagem simples."""
    m = str(motivo)
    if m == "categoria ainda em modo revisar":
        return "este assunto ainda não foi liberado para responder sozinho"
    if m == "o agente deixou nota interna":
        return "o agente pediu para uma pessoa conferir"
    if m.startswith('categoria "outro"'):
        return "assunto fora do padrão (sempre revisado)"
    if m.startswith("confianca "):
        return "o agente não teve certeza suficiente (" + m.replace("confianca ", "confiança ").replace(" abaixo de ", ", mínimo ") + ")"
    if m.startswith("checagem: "):
        return "resposta barrada por segurança (" + m[len("checagem: "):] + ")"
    return m


def _fila(repo, usuario: dict, config: Config) -> None:
    aviso = st.session_state.pop("aviso_painel", None)
    if aviso:
        st.success(aviso)
    itens = servico.fila(repo, usuario)
    try:
        resumo_ind = _indicadores_em_cache(repo, usuario, st.session_state.get("ind_periodo", "hoje"))
    except Exception:
        resumo_ind = None
    _faixa_da_fila(itens, config, resumo_ind)
    _treino_discreto(repo, usuario, config)
    if not itens:
        st.button("Atualizar", use_container_width=True)
        _indicadores(repo, usuario)
        return
    pos = st.session_state.get("pular", 0) % len(itens)
    m = itens[pos]
    ctx = m.get("contexto") or {}
    agente = ctx.get("agente") or {}

    st.caption(f"Mostrando {pos + 1} de {len(itens)}")
    recebida = ctx.get("recebida_em") or m.get("criado_em")
    restam = config.prazo_resposta_horas - (horas_desde(ctx.get("recebida_em")) or 0) if ctx.get("recebida_em") else None
    chips = f'<span class="chip canal">{html.escape(NOME_CANAL.get(m["canal"], m["canal"]))} · {html.escape(str(m["conta"]))}</span>'
    if restam is not None:
        classe = "urgente" if restam < 6 else "prazo"
        chips += f'<span class="chip {classe}">⏰ {"vence em " + _duracao(restam) if restam > 0 else "prazo vencido"}</span>'
    st.markdown(chips, unsafe_allow_html=True)
    st.caption(f"Recebida {_ha(recebida)}")
    if m["status"] == "erro":
        st.error(servico.explicar_erro_envio(m.get("erro"))[0])
        if "message_is_censored" in (m.get("erro") or ""):
            suspeitas = servico.palavras_nunca_aceitas(repo, usuario, m.get("resposta_final") or m.get("rascunho") or "", m["canal"])
            if suspeitas:
                st.warning("Palavras deste texto que a Shopee ainda não aceitou em nenhuma resposta anterior (as suspeitas): "
                           + ", ".join(suspeitas[:12]))
    if ctx.get("foto") or ctx.get("produto"):
        col_foto, col_info = st.columns([1, 2])
        if ctx.get("foto"):
            col_foto.image(ctx["foto"], use_container_width=True)
        if ctx.get("produto"):
            col_info.markdown(f"**{ctx['produto']}**")
            col_info.caption("Produto sobre o qual o cliente está perguntando")
        if ctx.get("link"):
            col_info.link_button("Ver o anúncio", ctx["link"])
    entrega = ctx.get("entrega") or {}
    if entrega:
        partes = [entrega.get("ultima_atualizacao")] if entrega.get("ultima_atualizacao") else []
        if entrega.get("em"):
            partes.append(f"em {entrega['em']}")
        if entrega.get("previsao"):
            partes.append(f"previsão de entrega {entrega['previsao']}")
        if partes:
            st.info("🚚 Rastreio do pedido: " + " · ".join(partes))
    historico = ctx.get("historico") or []
    if historico:
        with st.expander(f"Conversa anterior ({len(historico)})"):
            for h in historico:
                st.markdown(f"**{'Cliente' if h['de'] == 'cliente' else 'Loja'}:** {h['texto']}")
    st.markdown("**O cliente escreveu:**")
    st.markdown(f'<div class="msg-cliente">{html.escape(m["texto_cliente"])}</div>', unsafe_allow_html=True)
    if ctx.get("cliente_enviou_foto"):
        st.caption("O cliente já enviou foto nesta conversa.")

    if m.get("nota_interna"):
        st.warning(f"O agente pede atenção: {m['nota_interna']}")
    motivos = agente.get("motivos") or []
    if motivos:
        st.caption("Por que o agente não respondeu sozinho: " + "; ".join(_motivo_legivel(x) for x in motivos))
    if m.get("confianca") is not None:
        st.caption(f"Confiança do agente nesta resposta: {float(m['confianca']):.0%}")

    limite = LIMITE_CARACTERES[m["canal"]]
    chave_txt = f"txt_{m['id']}"
    rascunho = (m.get("rascunho") or "").strip()

    def _do_zero():
        st.session_state[chave_txt] = ""

    st.markdown("**Sua resposta ao cliente**")
    st.caption("A sugestão do agente já está preenchida. Edite, ou apague e escreva a sua: é o que será enviado "
               "e é com isso que o agente aprende.")
    texto = st.text_area("Resposta que será enviada", value=m.get("resposta_final") or rascunho, height=220,
                         key=chave_txt, label_visibility="collapsed")
    c_cont, c_zero = st.columns([3, 2])
    c_cont.caption(f"{len(texto.strip())}/{limite} caracteres")
    c_zero.button("Apagar e escrever a minha", on_click=_do_zero, key=f"zero_{m['id']}", use_container_width=True)
    for a in servico.avisos_do_texto(texto, m["canal"]):
        st.warning(a)

    assuntos = _sincronizar_assuntos(repo)
    atual = m.get("categoria") or m.get("categoria_sugerida") or "outro"
    categoria = st.selectbox("Assunto da mensagem (o agente aprende dentro deste assunto)", assuntos,
                             index=assuntos.index(atual) if atual in assuntos else len(assuntos) - 1,
                             format_func=_rotulo_categoria, key=f"cat_{m['id']}")
    _novo_assunto(repo, usuario, f"cat_{m['id']}", f"msg{m['id']}")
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
    if c1.button("Descartar (não responder)", use_container_width=True, key=f"desc_{m['id']}"):
        try:
            servico.descartar(repo, usuario, m["id"])
        except (servico.ErroAcao, servico.AcessoNegado) as exc:
            st.error(str(exc))
        else:
            st.session_state["aviso_painel"] = "Descartada (nenhuma resposta enviada)."
            st.rerun()
    if c2.button("Pular para a próxima", use_container_width=True, key=f"pular_{m['id']}"):
        st.session_state["pular"] = pos + 1
        st.rerun()
    st.divider()
    _indicadores(repo, usuario)


def _treino(repo, usuario: dict, config: Config) -> None:
    st.markdown("#### 🎓 Quais assuntos o agente já responde sozinho")
    st.caption(f"Cada assunto começa em **revisão** (uma pessoa aprova). Passa a **responder sozinho** quando tem "
               f"{config.min_revisoes} respostas revisadas e {config.taxa_aprovacao:.0%} ou mais enviadas sem nenhuma edição. "
               f"Mesmo liberado, o agente só envia sozinho se tiver certeza (confiança mínima de {config.confianca_minima:.0%}), "
               f"sem pedir conferência e sem barrar na checagem de segurança do texto.")
    admin = e_admin(usuario)
    for linha in servico.resumo_treino(repo, usuario, config):
        with st.container(border=True):
            st.markdown(f"**{_rotulo_categoria(linha['categoria'])}**")
            if not linha["promovivel"]:
                st.caption("🔒 Sempre passa por uma pessoa (nunca responde sozinho).")
                continue
            taxa = "—" if linha["taxa"] is None else f"{linha['taxa']:.0%}"
            if linha["modo"] == "auto":
                st.success(f"🤖 Responde sozinho · {linha['revisoes']} respostas revisadas · {taxa} sem edição")
                if st.button("Voltar a exigir revisão", key=f"rev_{linha['categoria']}", use_container_width=True):
                    servico.voltar_para_revisar(repo, usuario, linha["categoria"])
                    st.rerun()
                continue
            st.warning(f"👀 Uma pessoa revisa · {linha['revisoes']} respostas revisadas · {taxa} sem edição")
            st.progress(min(1.0, linha["revisoes"] / config.min_revisoes),
                        text=f"{linha['revisoes']} de {config.min_revisoes} revisões para liberar" +
                        (f" (faltam {linha['faltam']})" if linha["faltam"] else ""))
            if admin:
                with st.expander("Liberar agora, sem esperar as revisões (administrador)"):
                    st.caption("Use quando você já confia no agente neste assunto. Ele passa a responder sozinho "
                               "as mensagens em que tiver certeza. Dá para voltar atrás a qualquer momento.")
                    if st.button("Liberar este assunto para responder sozinho", key=f"lib_{linha['categoria']}",
                                 use_container_width=True):
                        servico.liberar_automatico(repo, usuario, linha["categoria"])
                        st.rerun()


def _ensinar(repo, usuario: dict) -> None:
    st.caption("Escreva uma pergunta de cliente e a resposta certa. O agente passa a usar como modelo "
               "(vale mais que qualquer outro exemplo). Nada é enviado a ninguém.")
    sucesso = st.session_state.pop("ensinou_ok", None)
    if sucesso:
        st.success(sucesso)
    versao = st.session_state.get("ensinar_v", 0)
    canal = st.radio("Canal", ["Shopee", "Mercado Livre"], horizontal=True, key=f"ens_canal_{versao}")
    categorias = [c for c in _sincronizar_assuntos(repo) if c != "outro"]
    categoria = st.selectbox("Tipo de pergunta", categorias, format_func=_rotulo_categoria, key=f"ens_cat_{versao}")
    _novo_assunto(repo, usuario, f"ens_cat_{versao}", f"ens{versao}")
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

    st.caption("Respostas que o agente enviou sozinho, sem ninguém aprovar. Confira se estão boas: "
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
            if ctx.get("foto"):
                st.image(ctx["foto"], width=120)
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
    _sincronizar_assuntos(repo)  # nomes dos assuntos criados pela equipe, para todas as telas
    telas = TELAS + (["Usuários"] if e_admin(usuario) else [])
    tela = st.radio("Tela", telas, horizontal=True, label_visibility="collapsed")
    if tela == "Responder":
        _fila(repo, usuario, config)
    elif tela == "Agente sozinho":
        _automaticas(repo, usuario)
    elif tela == "Ensinar":
        _ensinar(repo, usuario)
    elif tela == "Usuários":
        _usuarios(repo, usuario)
    elif tela == "Autonomia":
        _treino(repo, usuario, config)
    else:
        _historico(repo, usuario)
