"""Dashboard de margem de contribuicao - le do Supabase (tabelas
margin_monitor_pedidos e margin_monitor_itens, escritas por monitor.py via
supabase_writer.py; margin_monitor_custos, escrita por este proprio
dashboard quando o time preenche custo manualmente).

Rodar local:
    streamlit run dashboard.py
(precisa de SUPABASE_URL e SUPABASE_ANON_KEY no .env)

Publicado no Streamlit Community Cloud, as mesmas 2 variaveis vao em
"Secrets" do app (nao no .env, que nao sobe pro git).
"""

from __future__ import annotations

import io
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from datetime import time as hora_do_dia

import altair as alt
import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv

from minibike_controle import FUSO_BRASILIA, calcular_controle
from precificacao import (
    MARKETPLACES,
    Entrada,
    ErroPrecificacao,
    brl,
    calcular,
    cenario,
    detalhar,
    num,
    padroes_efetivos,
    pct1,
    resumo_whatsapp,
    status_simulacao,
)

load_dotenv()

st.set_page_config(page_title="Margem Grupo Amo", page_icon="📊", layout="wide")


def _config(chave: str) -> str:
    """Le de st.secrets (deploy) ou do .env (local).

    st.secrets lanca excecao so de ser acessado (nem precisa fazer lookup de
    chave) quando nao existe NENHUM secrets.toml - o que e o caso normal
    rodando local via `streamlit run` - por isso o acesso a st.secrets fica
    protegido, senao o fallback pro .env nunca seria alcancado.
    """
    try:
        if chave in st.secrets:
            return st.secrets[chave]
    except Exception:
        pass
    return os.environ[chave]


from atendimento.acesso_monitor import exigir_login  # noqa: E402

exigir_login(st, _config)  # nada abaixo roda sem usuario autorizado (lista MONITOR_USUARIOS nos Secrets)


def _hoje_brasilia() -> date:
    """date.today() usa o fuso do SERVIDOR - o dashboard roda no Streamlit
    Community Cloud, cujo relogio e UTC. Como Brasilia esta 3h atras, isso
    fazia "hoje" virar o dia seguinte 3h ANTES da meia-noite real em
    Brasilia (bug real, 2026-09-19: usuario viu o filtro "Hoje" mostrando
    20/09 as 21:33 de 19/09 no horario dele - que e so 00:33 UTC do dia
    20, o servidor ja tinha virado o dia). Usar isso em vez de
    date.today() em TUDO que precisa saber "que dia e hoje" pro time."""
    return (datetime.now(timezone.utc) - timedelta(hours=3)).date()


_PAGINA_SUPABASE = 1000


def _buscar_pagina(url: str, headers: dict, nome: str, inicio: int, contar: bool = False) -> tuple[list[dict], int | None]:
    h = {**headers, "Range": f"{inicio}-{inicio + _PAGINA_SUPABASE - 1}"}
    if contar:
        h["Prefer"] = "count=exact"
    resp = requests.get(f"{url}/rest/v1/{nome}", headers=h, params={"select": "*", "order": "processado_em.desc"}, timeout=30)
    resp.raise_for_status()
    total = None
    if contar:
        try:
            total = int(resp.headers.get("content-range", "").split("/")[1])
        except (IndexError, ValueError):
            total = None
    return resp.json(), total


# TTL 5 min (era 2): o monitor sincroniza a cada 5 min, e cada vez que o cache
# vence quem mexe num filtro espera a releitura da tabela inteira (2026-10-22:
# ~16 mil linhas por tabela, "o filtro de data nao funciona" = tela travada
# durante essa releitura). O botao Atualizar continua limpando o cache na hora.
@st.cache_data(ttl=300)
def carregar_tabela(nome: str) -> pd.DataFrame:
    """O Supabase tem um teto de 1000 linhas por resposta (db-max-rows) -
    ignora qualquer `limit` maior pedido na query. Passar so `limit=20000`
    sem paginar (bug real, achado em 2026-09-19: a tabela ja tinha milhares
    de pedidos por causa dos backfills, e o dashboard so via as 1000
    ULTIMAS gravadas - cortava praticamente todo o historico mais antigo).
    Pagina de verdade via Range; a 1a pagina ja traz o total (count=exact) e
    as demais vao em paralelo - sequencial levava ~8s por tabela."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    linhas, total = _buscar_pagina(url, headers, nome, 0, contar=True)
    if len(linhas) == _PAGINA_SUPABASE:
        if total:
            inicios = range(_PAGINA_SUPABASE, total, _PAGINA_SUPABASE)
            with ThreadPoolExecutor(max_workers=6) as pool:
                for pagina, _ in pool.map(lambda i: _buscar_pagina(url, headers, nome, i), inicios):
                    linhas.extend(pagina)
        else:  # servidor nao devolveu o total: volta pro modo sequencial
            inicio = _PAGINA_SUPABASE
            while True:
                pagina, _ = _buscar_pagina(url, headers, nome, inicio)
                linhas.extend(pagina)
                if len(pagina) < _PAGINA_SUPABASE:
                    break
                inicio += _PAGINA_SUPABASE

    df = pd.DataFrame(linhas)
    # Linhas gravadas pelo monitor DURANTE a carga deslocam a ordenacao entre
    # paginas e podem repetir uma linha - o id e unico, entao e seguro deduplicar.
    if "id" in df.columns:
        df = df.drop_duplicates("id")
    return df


@st.cache_data(ttl=300)
def carregar_ads_campanhas() -> pd.DataFrame:
    """Snapshot mais recente (ultimos 7 dias, recalculado 1x ao dia - ver
    ads_monitor_job.py) de gasto/faturamento/ROAS/TACOS por campanha."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_ads_campanhas",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        params={"select": "*", "order": "gasto.desc"},
        timeout=30,
    )
    resp.raise_for_status()
    return pd.DataFrame(resp.json())


@st.cache_data(ttl=300)
def carregar_anuncios_pausados() -> pd.DataFrame:
    """Snapshot dos anuncios pausados/deslistados (ver anuncios_pausados_job.py)."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    linhas: list[dict] = []
    inicio = 0
    while True:
        resp = requests.get(
            f"{url}/rest/v1/margin_monitor_anuncios_pausados",
            headers={**headers, "Range": f"{inicio}-{inicio + _PAGINA_SUPABASE - 1}"},
            params={"select": "*", "order": "id.asc"},
            timeout=30,
        )
        resp.raise_for_status()
        pagina = resp.json()
        linhas.extend(pagina)
        if len(pagina) < _PAGINA_SUPABASE:
            break
        inicio += _PAGINA_SUPABASE
    return pd.DataFrame(linhas)


_NOMES_MARKETPLACE_PAUSADOS = {"mercado_livre": "Mercado Livre", "shopee": "Shopee", "amazon": "Amazon", "tiktok": "TikTok Shop"}


def _renderizar_aba_pausados(df: pd.DataFrame) -> None:
    if df.empty:
        st.info(
            "Nenhum anúncio pausado registrado ainda - o job (anuncios_pausados_job.py) ainda não rodou "
            "ou a tabela não foi criada (ver supabase_schema_anuncios_pausados.sql)."
        )
        return

    df = df.copy()
    df["preco"] = pd.to_numeric(df["preco"], errors="coerce")
    df["estoque"] = pd.to_numeric(df["estoque"], errors="coerce")
    df["Marketplace"] = df["marketplace"].map(_NOMES_MARKETPLACE_PAUSADOS).fillna(df["marketplace"])
    df["pausado_desde_dt"] = (pd.to_datetime(df["pausado_desde"], utc=True, errors="coerce") - pd.Timedelta(hours=3)).dt.tz_localize(None)
    atualizado = pd.to_datetime(df["atualizado_em"], utc=True, errors="coerce").max()
    if pd.notna(atualizado):
        st.caption(f"Snapshot de {(atualizado - pd.Timedelta(hours=3)).strftime('%d/%m %H:%M')} (horário de Brasília). Amazon e TikTok Shop não entram: o monitor não integra o catálogo desses canais.")

    resumo = df.groupby("Marketplace").size()
    colunas_kpi = st.columns(len(resumo) + 1)
    colunas_kpi[0].metric("Total pausados", int(len(df)))
    for col, (mkt, qtd) in zip(colunas_kpi[1:], resumo.items()):
        col.metric(mkt, int(qtd))

    por_conta = (
        df.groupby(["Marketplace", "conta"]).size().reset_index(name="Pausados").sort_values("Pausados", ascending=False)
    )
    por_conta["Conta"] = por_conta["conta"].map(_nome_conta)

    f1, f2, f3 = st.columns([1, 1, 2])
    mkts = sorted(df["Marketplace"].unique())
    mkt_sel = f1.selectbox("Marketplace", ["Todos"] + mkts, key="pausados_mkt")
    base = df if mkt_sel == "Todos" else df[df["Marketplace"] == mkt_sel]
    contas = sorted(base["conta"].unique())
    conta_sel = f2.selectbox("Conta", ["Todas"] + contas, format_func=lambda c: c if c == "Todas" else _nome_conta(c), key="pausados_conta")
    if conta_sel != "Todas":
        base = base[base["conta"] == conta_sel]
    motivos = sorted(base["motivo"].dropna().unique())
    motivos_sel = f3.multiselect("Motivo", motivos, key="pausados_motivo")
    if motivos_sel:
        base = base[base["motivo"].isin(motivos_sel)]
    busca = st.text_input("Buscar por título, SKU ou código do anúncio", key="pausados_busca").strip().lower()
    if busca:
        texto = (base["titulo"].fillna("") + " " + base["sku"].fillna("") + " " + base["anuncio_id"].fillna("")).str.lower()
        base = base[texto.str.contains(busca, regex=False)]

    col_tabela, col_resumo = st.columns([4, 1])
    with col_resumo:
        st.markdown("**Por conta**")
        st.dataframe(por_conta[["Marketplace", "Conta", "Pausados"]], hide_index=True, use_container_width=True)
    with col_tabela:
        base = base.sort_values(["Marketplace", "conta", "pausado_desde_dt"], ascending=[True, True, False])
        st.dataframe(
            base[["Marketplace", "conta", "anuncio_id", "titulo", "sku", "preco", "estoque", "motivo", "pausado_desde_dt", "link"]],
            hide_index=True,
            use_container_width=True,
            column_config={
                "conta": "Conta",
                "anuncio_id": "Anúncio",
                "titulo": "Título",
                "sku": "SKU",
                "preco": st.column_config.NumberColumn("Preço", format="R$ %.2f"),
                "estoque": st.column_config.NumberColumn("Estoque", format="%d"),
                "motivo": "Motivo",
                "pausado_desde_dt": st.column_config.DatetimeColumn("Última alteração", format="DD/MM/YYYY HH:mm"),
                "link": st.column_config.LinkColumn("Link", display_text="abrir"),
            },
        )
        st.caption(f"{len(base)} anúncio(s) na lista. \"Última alteração\" é a data em que o anúncio foi mexido pela última vez no marketplace (aproxima quando foi pausado).")
        st.download_button(
            "⬇️ Baixar lista (CSV)",
            base.drop(columns=["pausado_desde_dt"]).to_csv(index=False).encode("utf-8-sig"),
            file_name="anuncios_pausados.csv",
            mime="text/csv",
        )


def carregar_saude_contas() -> list[dict]:
    """Retrato mais recente da saude de cada conta (ver atendimento/saude.py e supabase_schema_saude_contas.sql)."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_saude_contas",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        params={"select": "*", "order": "marketplace.asc,conta.asc", "limit": 100},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


_SITUACAO_SAUDE = {"ok": ("🟢", "Tudo certo"), "atencao": ("🟠", "Atenção"), "falhou": ("🔴", "Em risco"), "sem_dados": ("⚪", "Sem dados")}


@st.cache_data(ttl=300, show_spinner=False)
def _saude_contas_em_cache() -> list[dict]:
    return carregar_saude_contas()


_COR_SAUDE = {"ok": "#1f9d55", "atencao": "#e8890c", "falhou": "#d64545", "sem_dados": "#6b7280"}


def _renderizar_saude_compacta() -> None:
    """Faixa compacta (uma 'pilula' por conta) para o topo da visao geral. Nao derruba a pagina se a tabela faltar."""
    import html
    import importlib

    from atendimento import saude as modulo_saude

    # No Streamlit Cloud o processo antigo pode manter na memoria a versao anterior do modulo (sem o codigo novo)
    if not hasattr(modulo_saude, "chip_da_conta"):
        modulo_saude = importlib.reload(modulo_saude)
    chip_da_conta = modulo_saude.chip_da_conta

    try:
        contas = _saude_contas_em_cache()
    except Exception:
        return
    if not contas:
        return
    contas = sorted(contas, key=lambda c: (c["marketplace"], c["conta"]))
    pilulas = []
    for c in contas:
        titulo, detalhe = chip_da_conta(c)
        cor = _COR_SAUDE.get(c["nivel"], _COR_SAUDE["sem_dados"])
        pilulas.append(
            f'<div style="flex:1 1 150px;min-width:150px;border-left:5px solid {cor};background:{cor}1f;'
            f'border-radius:6px;padding:5px 10px;line-height:1.25">'
            f'<div style="font-weight:700;font-size:0.9rem">{html.escape(titulo)}</div>'
            f'<div style="font-size:0.75rem;opacity:.85">{html.escape(detalhe)}</div></div>'
        )
    st.markdown(
        '<div style="font-weight:700;margin:2px 0 4px">🩺 Saúde das contas '
        '<span style="font-weight:400;font-size:0.75rem;opacity:.7">· detalhes na aba "Saúde das contas"</span></div>'
        '<div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px">' + "".join(pilulas) + "</div>",
        unsafe_allow_html=True,
    )


def _renderizar_aba_saude(contas: list[dict]) -> None:
    from atendimento.saude import nome_da_conta

    if not contas:
        st.info("Ainda não há dados de saúde das contas. O robô de atendimento coleta a cada 30 minutos; se a tabela ainda não foi "
                "criada, rode `supabase_schema_saude_contas.sql` no SQL Editor do Supabase.")
        return
    contas = sorted(contas, key=lambda c: (c["marketplace"], c["conta"]))
    atualizado = max(pd.to_datetime(c["atualizado_em"], utc=True) for c in contas)
    idade_h = (pd.Timestamp.now(tz="UTC") - atualizado).total_seconds() / 3600
    st.caption(f"Atualizado às {(atualizado - pd.Timedelta(hours=3)).strftime('%d/%m %H:%M')} (horário de Brasília), a cada 30 minutos.")
    if idade_h > 2:
        st.warning(f"Os dados estão desatualizados há {idade_h:.0f} h. Confira se o robô de atendimento está rodando na VM.")
    por_situacao = {k: sum(1 for c in contas if c["nivel"] == k) for k in _SITUACAO_SAUDE}
    colunas = st.columns(4)
    for col, (chave, (emoji, texto)) in zip(colunas, _SITUACAO_SAUDE.items()):
        if chave != "sem_dados" or por_situacao[chave]:
            col.metric(f"{emoji} {texto}", f"{por_situacao[chave]} de {len(contas)}")
    for marketplace, titulo, meta in (
        ("mercado_livre", "Mercado Livre — reputação (a meta é ficar sempre VERDE)", ""),
        ("shopee", "Shopee — manutenção do Vendedor Indicado", ""),
    ):
        grupo = [c for c in contas if c["marketplace"] == marketplace]
        if not grupo:
            continue
        st.markdown(f"### {titulo}")
        for c in grupo:
            emoji, texto = _SITUACAO_SAUDE.get(c["nivel"], ("⚪", c["nivel"]))
            with st.container(border=True):
                st.markdown(f"**{emoji} {nome_da_conta(c['marketplace'], c['conta'])}** · {texto}")
                if c.get("reputacao"):
                    st.caption(c["reputacao"])
                if c.get("resumo"):
                    (st.error if c["nivel"] == "falhou" else st.warning if c["nivel"] == "atencao" else st.success)(c["resumo"])
                metricas = c.get("metricas") or []
                if metricas:
                    tabela = pd.DataFrame([{
                        "Grupo": m["grupo"], "Indicador": m["nome"], "Atual": m["texto_valor"], "Meta": m["meta_texto"],
                        "Situação": " ".join(_SITUACAO_SAUDE.get(m["situacao"], ("⚪", ""))),
                    } for m in metricas])
                    for nome_grupo, parte in tabela.groupby("Grupo", sort=False):
                        with st.expander(nome_grupo, expanded=nome_grupo != "Desempenho da loja"):
                            st.dataframe(parte.drop(columns=["Grupo"]), hide_index=True, use_container_width=True)
    st.caption(
        "Mercado Livre: limites do painel de Reputação (reclamações 2%, cancelamentos 1,5%, atrasos 10%, últimos 60 dias); "
        "🟠 a partir de 40% do limite, como o próprio ML avisa. A cor vem direto do ML. Mediações não aparecem na API. "
        "Shopee: a API não informa o status do programa Vendedor Indicado; acompanhamos os indicadores que ele cobra e que a API fornece "
        "(anúncios falsificados excluídos, taxa de resposta do chat, avaliação da loja). A Shopee atualiza o programa uma vez por semana: "
        "o painel dela é a palavra final."
    )


META_TACOS_ADS = 10.0
META_ROAS_ADS = 5.0


def _renderizar_aba_ads(df_todas: pd.DataFrame, marketplace: str) -> None:
    df = df_todas[df_todas["marketplace"] == marketplace].copy()
    if df.empty:
        st.info("Nenhuma campanha encontrada ainda - o job diário (ads_monitor_job.py) ainda não rodou pra essa loja/conta.")
        return

    for col in ("gasto", "faturamento", "roas", "tacos"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    df["alerta"] = df.apply(lambda r: "🔴" if r["tacos"] > META_TACOS_ADS or r["roas"] < META_ROAS_ADS else "🟢", axis=1)

    gasto_total = df["gasto"].sum()
    faturamento_total = df["faturamento"].sum()
    tacos_geral = round(gasto_total / faturamento_total * 100, 2) if faturamento_total else 0.0
    fora_da_meta = int((df["tacos"] > META_TACOS_ADS).sum())
    roas_baixo = int((df["roas"] < META_ROAS_ADS).sum())

    st.caption(f"Últimos {int(df['dias_periodo'].iloc[0]) if not df.empty else 7} dias · meta: TACOS ≤ {META_TACOS_ADS:.0f}% e ROAS ≥ {META_ROAS_ADS:.0f}")

    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("Gasto em Ads (todas as contas)", f"R$ {gasto_total:,.2f}")
    col2.metric("Faturamento atribuído", f"R$ {faturamento_total:,.2f}")
    col3.metric(
        "TACOS geral",
        f"{tacos_geral:.1f}%",
        delta=f"{tacos_geral - META_TACOS_ADS:+.1f}pp vs meta",
        delta_color="inverse",
    )
    col4.metric("Campanhas c/ TACOS > meta", fora_da_meta)
    col5.metric("Campanhas c/ ROAS < meta", roas_baixo)

    contas = sorted(df["conta"].unique())
    conta_selecionada = st.selectbox("Ver por conta", ["Todas as contas (consolidado)"] + contas, key=f"conta_ads_{marketplace}")
    df_filtrado = df if conta_selecionada.startswith("Todas") else df[df["conta"] == conta_selecionada]

    df_filtrado = df_filtrado.sort_values(["alerta", "tacos"], ascending=[True, False])
    colunas = ["alerta", "conta", "campanha_nome", "gasto", "faturamento", "tacos", "roas"]
    st.dataframe(
        df_filtrado[colunas],
        hide_index=True,
        use_container_width=True,
        column_config={
            "alerta": "",
            "conta": "Conta",
            "campanha_nome": "Campanha",
            "gasto": st.column_config.NumberColumn("Gasto Ads", format="R$ %.2f"),
            "faturamento": st.column_config.NumberColumn("Faturamento", format="R$ %.2f"),
            "tacos": st.column_config.NumberColumn("TACOS", format="%.1f%%"),
            "roas": st.column_config.NumberColumn("ROAS", format="%.2fx"),
        },
    )


ESTOQUE_INICIAL_MINIBIKE = 3180  # recebido em 02/10/2026
LIBERACAO_MINIBIKE = (date(2026, 10, 2), hora_do_dia(20, 0))  # liberado pra venda as 20h de 02/10
META_DIA_MINIBIKE = 30  # un/dia


def _renderizar_controle_minibike(itens_todos: pd.DataFrame) -> None:
    """Unidades/margem do minibike por marketplace + dias de estoque. Independe
    dos filtros de periodo/canal da barra lateral (e controle de lancamento,
    acompanha desde a liberacao)."""
    st.subheader("🚴 Controle — Minibike")
    with st.expander("⚙️ Parâmetros (estoque recebido, liberação pra venda e meta)"):
        c1, c2, c3, c4 = st.columns(4)
        meta = c4.number_input("Meta (un/dia)", min_value=1, value=META_DIA_MINIBIKE, step=1, key="mb_meta")
        estoque = c1.number_input("Estoque recebido (peças)", min_value=0, value=ESTOQUE_INICIAL_MINIBIKE, step=10, key="mb_estoque")
        dia_lib = c2.date_input("Data de liberação", value=LIBERACAO_MINIBIKE[0], key="mb_dia")
        hora_lib = c3.time_input("Hora de liberação", value=LIBERACAO_MINIBIKE[1], key="mb_hora")

    liberacao = datetime.combine(dia_lib, hora_lib, tzinfo=FUSO_BRASILIA)
    r = calcular_controle(itens_todos, estoque, liberacao, datetime.now(FUSO_BRASILIA))
    if r.unidades == 0:
        st.info("Nenhuma venda do minibike desde a liberação.")
        return

    margem_total = float(r.por_canal.loc[r.por_canal["canal"] == "TOTAL", "margem"].iloc[0])
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric("Unidades", f"{r.unidades:,.0f}".replace(",", "."))
    k2.metric("Margem", f"R$ {margem_total:,.0f}")
    k3.metric("Margem/unid.", f"R$ {margem_total / r.unidades:,.0f}")
    k4.metric("Estoque", f"{r.estoque_atual:,.0f}".replace(",", "."), delta=f"de {r.estoque_inicial:,.0f}".replace(",", "."), delta_color="off")
    k5.metric("Dias de estoque", f"{r.dias_estoque:,.0f}" if r.dias_estoque else "—")
    if r.ritmo_dia is not None:
        k6.metric(
            f"Ritmo vs meta ({meta}/dia)",
            f"{r.ritmo_dia:,.1f} un/dia".replace(".", ","),
            delta=f"{r.ritmo_dia / meta * 100 - 100:+,.0f}% da meta".replace(",", "."),
        )
        faltam = f"{max(meta - r.ritmo_dia, 0):.1f}".replace(".", ",")
        estoque_fmt = f"{r.estoque_atual:,.0f}".replace(",", ".")
        st.caption(
            f"Meta de **{meta} un/dia**: atingimento de **{r.ritmo_dia / meta * 100:.0f}%** · faltam **{faltam} un/dia** pra bater · "
            f"vendendo a meta, o estoque de {estoque_fmt} dura **{r.estoque_atual / meta:.0f} dias** "
            f"(esgota por volta de {(datetime.now(FUSO_BRASILIA) + timedelta(days=r.estoque_atual / meta)):%d/%m/%Y})."
        )

    if r.dias_estoque:
        faixa = (
            f"{r.dias_estoque_min:,.0f} a {r.dias_estoque_max:,.0f} dias"
            if r.dias_estoque_max
            else f"a partir de {r.dias_estoque_min:,.0f} dias"
        )
        ritmo_24h = f" · últimas 24h: {r.ritmo_24h:,.0f} un" if r.ritmo_24h is not None else " · (ainda sem 24h completas de venda)"
        st.caption(
            f"Ritmo: **{r.ritmo_dia:,.1f} un/dia** ({r.unidades:,.0f} un em {r.horas_expostas:,.1f}h de venda × 24){ritmo_24h}. "
            f"Esgota por volta de **{r.esgota_em:%d/%m/%Y}** mantido o ritmo. "
            f"Faixa de confiança (95%, pouca amostra = faixa larga): **{faixa}**."
        )

    tabela = r.por_canal.rename(columns={"canal": "Marketplace"})
    st.dataframe(
        tabela,
        hide_index=True,
        use_container_width=True,
        column_config={
            "pedidos": st.column_config.NumberColumn("Pedidos", format="%d"),
            "unidades": st.column_config.NumberColumn("Unidades", format="%d"),
            "receita": st.column_config.NumberColumn("Receita", format="R$ %.2f"),
            "cmv": st.column_config.NumberColumn("CMV", format="R$ %.2f"),
            "margem": st.column_config.NumberColumn("Margem", format="R$ %.2f"),
            "margem_pct": st.column_config.NumberColumn("Margem %", format="%.1f%%"),
            "margem_por_unid": st.column_config.NumberColumn("Margem / unidade", format="R$ %.2f"),
        },
    )

    st.markdown("###### Vendas por dia — ajustadas pelas horas em que o produto esteve à venda")
    por_dia = r.por_dia.assign(pct_meta=(r.por_dia["equiv_dia"] / meta * 100).round(0))
    st.dataframe(
        por_dia,
        hide_index=True,
        use_container_width=True,
        column_config={
            "dia": st.column_config.DateColumn("Dia", format="DD/MM/YYYY"),
            "unidades": st.column_config.NumberColumn("Unidades", format="%d"),
            "horas_expostas": st.column_config.NumberColumn("Horas à venda", format="%.1f h"),
            "equiv_dia": st.column_config.NumberColumn("Equivalente por dia (un/h × 24)", format="%.1f"),
            "pct_meta": st.column_config.NumberColumn("% da meta", format="%d%%"),
        },
    )

    if r.itens_sem_custo:
        st.warning(f"{r.itens_sem_custo} item(ns) sem custo cadastrado - a margem deles está superestimada.")
    st.caption(
        "Por que não 'vendas por dia': o estoque só foi liberado às 20h de 02/10, então o dia 02 teve poucas horas de venda "
        "e a média por dia calendário subestimaria o ritmo. Aqui o ritmo é por hora de exposição. Hora da venda = hora em que o "
        "monitor gravou o pedido (~5 min). Estoque atual = recebido − vendido nos marketplaces monitorados (não enxerga outras saídas). "
        "Amazon: comissão 15% + tarifa DBA (peso estimado, ver config.yaml); ML e Shopee usam valores reais."
    )


ARREDONDAMENTOS = {"0": "Não arredondar", "90": "Final ,90", "99": "Final ,99"}


@st.cache_data(ttl=60, show_spinner=False)
def _ler_padroes_precificacao() -> dict:
    """{marketplace: linha} da tabela de padroes salvos pelo time."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_precificacao_padroes",
        params={"select": "marketplace,imposto_pct,ads_pct,outros_pct,embalagem,etiquetas,arredondar"},
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        timeout=15,
    )
    resp.raise_for_status()
    return {r["marketplace"]: r for r in resp.json()}


def carregar_padroes_precificacao() -> tuple[dict, str | None]:
    """(padroes salvos, erro). Se a tabela ainda nao existe, a calculadora segue com
    os padroes do codigo e avisa na tela."""
    try:
        return _ler_padroes_precificacao(), None
    except Exception as e:  # noqa: BLE001 - tabela ausente, rede, chave: nao pode derrubar a aba
        return {}, str(e)


def salvar_padroes_precificacao(marketplace: str, valores: dict) -> None:
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    payload = {
        "marketplace": marketplace,
        "imposto_pct": valores["imposto_pct"],
        "ads_pct": valores["ads_pct"],
        "outros_pct": valores["outros_pct"],
        "embalagem": valores["embalagem"],
        "etiquetas": valores["etiquetas"],
        "arredondar": valores["arredondar"],
        "atualizado_em": pd.Timestamp.utcnow().isoformat(),
    }
    resp = requests.post(
        f"{url}/rest/v1/margin_monitor_precificacao_padroes?on_conflict=marketplace",
        json=[payload],
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        },
        timeout=15,
    )
    resp.raise_for_status()
    _ler_padroes_precificacao.clear()


def _sem_formula(texto: str) -> str:
    """Dois "$" na mesma linha viram formula (LaTeX) no markdown do Streamlit."""
    return texto.replace("$", "\\$")


def _renderizar_calculadora_precos() -> None:
    """Informa o custo do produto e devolve o preco a cadastrar em cada marketplace
    (hoje so a Temu; os outros entram em precificacao.MARKETPLACES). Independe dos
    filtros da barra lateral. Custos fixos: padrao salvo no Supabase (margin_monitor_precificacao_padroes)."""
    st.subheader("🧮 Calculadora de preços")
    st.caption("Informe o custo do produto e o lucro desejado: o preço sai pronto para cadastrar. Marketplace por marketplace, começando pela Temu.")
    mid = st.selectbox("Marketplace", list(MARKETPLACES), format_func=lambda k: MARKETPLACES[k].nome, key="pc_mkt")
    mkt = MARKETPLACES[mid]
    k = lambda campo: f"pc_{mid}_{campo}"  # noqa: E731 - chaves por marketplace (cada um tem Ads/imposto proprios)

    salvos, erro_leitura = carregar_padroes_precificacao()

    def padroes_da_tela() -> dict:
        """Padroes vigentes (salvos por cima dos do codigo) no formato das chaves da tela."""
        p = padroes_efetivos(mkt, salvos.get(mid))
        return {
            "imp": p["imp"], "ads": p["ads"], "ext": p["ext"],
            "emb": brl(p["emb"]).replace("R$ ", ""), "etq": brl(p["etq"]).replace("R$ ", ""),
            "arred": ARREDONDAMENTOS[p["arr"]],
        }

    padroes = padroes_da_tela()
    for campo, valor in padroes.items():
        st.session_state.setdefault(k(campo), valor)
    st.session_state.setdefault(k("luc"), 20.0)
    st.session_state.setdefault(k("modo"), "%")
    for campo in ("nome", "compra", "x1n", "x1v", "x2n", "x2v", "sim"):
        st.session_state.setdefault(k(campo), "")

    def novo_produto():
        for campo in ("nome", "compra", "x1n", "x1v", "x2n", "x2v", "sim"):
            st.session_state[k(campo)] = ""

    def restaurar_padroes():
        _ler_padroes_precificacao.clear()  # pega o que o time salvou por ultimo
        recarregados, _ = carregar_padroes_precificacao()
        p = padroes_efetivos(mkt, recarregados.get(mid))
        valores = {
            "imp": p["imp"], "ads": p["ads"], "ext": p["ext"],
            "emb": brl(p["emb"]).replace("R$ ", ""), "etq": brl(p["etq"]).replace("R$ ", ""),
            "arred": ARREDONDAMENTOS[p["arr"]],
        }
        for campo, valor in valores.items():
            st.session_state[k(campo)] = valor
        st.session_state["pc_msg"] = ("info", "Valores restaurados para o padrão salvo.")

    def salvar_como_padrao():
        rotulo_para_codigo = {v: c for c, v in ARREDONDAMENTOS.items()}
        valores = {
            "imposto_pct": float(st.session_state[k("imp")]),
            "ads_pct": float(st.session_state[k("ads")]),
            "outros_pct": float(st.session_state[k("ext")]),
            "embalagem": num(st.session_state[k("emb")]),
            "etiquetas": num(st.session_state[k("etq")]),
            "arredondar": rotulo_para_codigo[st.session_state[k("arred")]],
        }
        try:
            salvar_padroes_precificacao(mid, valores)
        except Exception as e:  # noqa: BLE001
            st.session_state["pc_msg"] = ("erro", f"Não foi possível salvar: {e}")
        else:
            st.session_state["pc_msg"] = ("ok", f"Padrão da {mkt.nome} salvo: vale para todo o time até ser alterado de novo.")

    atuais = {
        "imp": st.session_state[k("imp")], "ads": st.session_state[k("ads")], "ext": st.session_state[k("ext")],
        "emb": f"{num(st.session_state[k('emb')]):.2f}", "etq": f"{num(st.session_state[k('etq')]):.2f}",
        "arred": st.session_state[k("arred")],
    }
    base = {**padroes, "emb": f"{num(padroes['emb']):.2f}", "etq": f"{num(padroes['etq']):.2f}"}
    alterado = atuais != base

    resumo_fixos = (
        f"imposto {st.session_state[k('imp')]:g}% · Ads {st.session_state[k('ads')]:g}% · "
        f"embalagem {st.session_state[k('emb')] or '0,00'} · etiquetas {st.session_state[k('etq')] or '0,00'}"
        + (" · ✏️ alterado, não salvo" if alterado else "")
    ).replace(".", ",")
    st.caption(_sem_formula(f"Custos fixos em uso: {resumo_fixos}"))
    # titulo fixo: se mudasse a cada edicao, o Streamlit recriaria o bloco e ele fecharia
    with st.expander("⚙️ Custos fixos (editar / salvar como padrão)"):
        st.caption(
            "Já vêm preenchidos com o padrão salvo. Altere e clique em **Salvar como padrão** para manter o valor "
            "para todos os produtos e para o time; sem salvar, a alteração vale só nesta sessão. "
            "O salvamento inclui o arredondamento."
        )
        n1, n2, n3 = st.columns(3)
        imp = n1.number_input("Alíquota de imposto (%)", min_value=0.0, max_value=100.0, step=0.5, format="%.1f", key=k("imp"))
        ads = n2.number_input(
            "Ads e campanhas (%)", min_value=0.0, max_value=100.0, step=0.5, format="%.1f", key=k("ads"),
            help="Reserva para anúncios e descontos em campanhas." + (" Na Temu, Ads para vendedor local ainda não foi confirmado: reserva padrão de 8%." if mid == "temu" else ""),
        )
        ext = n3.number_input("Outros custos (%)", min_value=0.0, max_value=100.0, step=0.5, format="%.1f", key=k("ext"), help="Opcional: ex. provisão para devoluções.")
        f1, f2, f3 = st.columns([2, 2, 2])
        emb = f1.text_input("Embalagem (R$)", key=k("emb"), placeholder="0,00")
        etq = f2.text_input("Etiquetas e adesivos (R$)", key=k("etq"), placeholder="0,00")
        f3.button("Salvar como padrão", on_click=salvar_como_padrao, type="primary", use_container_width=True, disabled=not alterado)
        f3.button("Restaurar padrões", on_click=restaurar_padroes, use_container_width=True)
        if erro_leitura:
            st.warning(
                "Não consegui ler os padrões salvos (usando os do sistema). Se é a primeira vez, aplique no Supabase o SQL "
                f"`supabase_schema_precificacao_padroes.sql`. Detalhe: {erro_leitura[:160]}"
            )
        msg = st.session_state.pop("pc_msg", None)
        if msg:
            {"ok": st.success, "erro": st.error, "info": st.info}[msg[0]](msg[1])

    cab, btn = st.columns([5, 1])
    cab.markdown("###### Produto (R$ por unidade)")
    btn.button("Novo produto", on_click=novo_produto, use_container_width=True)
    p1, p2 = st.columns([3, 2])
    nome = p1.text_input("Nome ou SKU", key=k("nome"))
    compra = p2.text_input("Custo de compra ou produção", key=k("compra"), placeholder="0,00")
    x1, x2, x3, x4 = st.columns([3, 2, 3, 2])
    x1.text_input("Custo extra 1 (nome)", key=k("x1n"))
    x2.text_input("Valor", key=k("x1v"), placeholder="0,00")
    x3.text_input("Custo extra 2 (nome)", key=k("x2n"))
    x4.text_input("Valor", key=k("x2v"), placeholder="0,00")

    st.markdown("###### Lucro")
    l1, l2, l3 = st.columns([2, 2, 3])
    modo = l1.radio("Lucro desejado em", ["%", "R$"], horizontal=True, key=k("modo"))
    luc = l2.number_input("Lucro desejado", min_value=0.0, step=1.0, format="%.2f", key=k("luc"))
    arr_label = l3.selectbox("Arredondamento", list(ARREDONDAMENTOS.values()), key=k("arred"))
    arredondar = {v: c for c, v in ARREDONDAMENTOS.items()}[arr_label]

    custo = num(compra) + num(emb) + num(etq) + num(st.session_state[k("x1v")]) + num(st.session_state[k("x2v")])
    e = Entrada(
        custo=custo, imposto_pct=imp, ads_pct=ads, outros_pct=ext, comissao_pct=mkt.comissao_pct,
        tarifa_fixa=mkt.tarifa_fixa, modo_lucro="pct" if modo == "%" else "brl", lucro=luc, arredondar=arredondar,
    )
    try:
        r = calcular(e)
    except ErroPrecificacao as erro:
        if erro.codigo == "custo":
            st.info(str(erro))
        else:
            st.error(str(erro))
        return

    st.divider()
    st.metric(f"Preço base para cadastrar na {mkt.nome}", brl(r.preco), help="É o valor que você recebe por unidade, antes dos impostos.")
    extra = f"Markup sobre o custo: **{r.markup:.2f}x**".replace(".", ",")
    if abs(r.preco - r.preco_exato) > 0.004:
        extra += f" · preço sem arredondar: **{brl(round(r.preco_exato, 2))}**"
    st.caption(_sem_formula(extra + f" · preço mínimo (lucro zero): **{brl(r.preco_minimo)}**"))  # "$" solto vira formula no markdown

    segmentos = [
        ("Custo", r.custo + r.tarifa_fixa, "#7f8c9a"), ("Impostos", r.impostos, "#e67e22"),
        ("Comissão", r.comissao, "#9b59b6"), ("Ads e campanhas", r.ads, "#3498db"),
        ("Outros custos", r.outros, "#f1c40f"), ("Lucro", max(r.lucro, 0.0), "#2ecc71"),
    ]
    seg = pd.DataFrame([{"segmento": n, "valor": v, "pct": v / r.preco * 100, "cor": c} for n, v, c in segmentos if v > 0.005])
    barra = (
        alt.Chart(seg.assign(grupo="Preço")).mark_bar()
        .encode(
            x=alt.X("pct:Q", stack="zero", title=None, scale=alt.Scale(domain=[0, 100]), axis=alt.Axis(format=".0f", labelExpr="datum.value + '%'")),
            y=alt.Y("grupo:N", title=None, axis=None),
            color=alt.Color("segmento:N", scale=alt.Scale(domain=list(seg["segmento"]), range=list(seg["cor"])), legend=None),
            tooltip=["segmento", alt.Tooltip("valor:Q", format=".2f"), alt.Tooltip("pct:Q", format=".1f")],
        )
        .properties(height=90)
    )
    st.altair_chart(barra, use_container_width=True)
    leg = seg.assign(Valor=seg["valor"].map(brl), Pct=(seg["pct"] / 100).map(pct1))[["segmento", "Valor", "Pct"]]
    st.dataframe(leg.rename(columns={"segmento": "Componente", "Pct": "% do preço"}), hide_index=True, use_container_width=True)

    st.markdown("###### Cenários de margem")
    margens = [0, 5, 10, 15, 20, 25, 30]
    meta_pct = luc if modo == "%" else r.margem * 100
    if all(abs(meta_pct - m) > 0.05 for m in margens):
        margens = sorted(margens + [round(meta_pct, 1)])
    linhas = []
    for m in margens:
        c = cenario(m / 100, e)
        if c is None:
            continue
        linha = {"Margem": f"{m:g}%".replace(".", ",") + (" ◀ meta" if abs(m - meta_pct) <= 0.05 else ""), "Preço base": brl(c.preco), "Impostos": brl(c.impostos)}
        if ads > 0:
            linha["Ads"] = brl(c.ads)
        if ext > 0:
            linha["Outros"] = brl(c.outros)
        linha["Lucro"] = f"{brl(c.lucro)} ({pct1(c.margem)})"
        linha["Markup"] = f"{c.markup:.2f}x".replace(".", ",")
        linhas.append(linha)
    st.dataframe(pd.DataFrame(linhas), hide_index=True, use_container_width=True)

    st.markdown("###### Simular um preço")
    texto_sim = st.text_input("Preço base a simular (R$)", key=k("sim"), placeholder=brl(r.preco).replace("R$ ", ""))
    if num(texto_sim) > 0:
        sim = detalhar(num(texto_sim), e)
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Lucro", brl(sim.lucro), delta=f"{brl(sim.preco - r.preco)} vs. calculado", delta_color="off", delta_arrow="off")
        s2.metric("Margem", pct1(sim.margem))
        s3.metric("Impostos + Ads + outros", brl(sim.impostos + sim.ads + sim.outros))
        s4.metric("Markup", f"{sim.markup:.2f}x".replace(".", ","))
        situacao = status_simulacao(sim, r)
        if situacao == "prejuizo":
            st.error("Prejuízo")
        elif situacao == "abaixo":
            st.warning("Abaixo do lucro desejado")
        else:
            st.success("Lucro desejado ou acima")
        st.caption(_sem_formula(f"Faixas: prejuízo abaixo de {brl(r.preco_minimo)} · lucro menor até {brl(r.preco)} · lucro desejado a partir daí."))

    st.markdown("###### Resumo para copiar / WhatsApp")
    st.code(resumo_whatsapp(nome, mkt, e, r), language=None)


SEM_CATEGORIA = "Sem categoria"


@st.cache_data(ttl=120)
def carregar_categorias_produto() -> dict[str, str]:
    """{codigo_pai: categoria} - margin_monitor_categorias e escrita so
    pelo backend (recalcular_categoria_pendente, via API do Meli), o
    dashboard so le. Nao usa carregar_tabela porque essa tabela nao tem
    coluna processado_em (usa atualizado_em)."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    categorias: dict[str, str] = {}
    inicio = 0
    while True:
        resp = requests.get(
            f"{url}/rest/v1/margin_monitor_categorias",
            headers={**headers, "Range": f"{inicio}-{inicio + _PAGINA_SUPABASE - 1}"},
            params={"select": "codigo_pai,categoria"},
            timeout=30,
        )
        resp.raise_for_status()
        pagina = resp.json()
        categorias.update({r["codigo_pai"]: r["categoria"] for r in pagina})
        if len(pagina) < _PAGINA_SUPABASE:
            break
        inicio += _PAGINA_SUPABASE

    return categorias


def _codigo_pai(sku: str) -> str:
    """Convencao Amo Shoes: SKU = codigo_pai (N digitos) + tamanho (2
    digitos) - confirmado contra dado real (SKU 916039 = "Tamanho: 39" no
    proprio extrato do Mercado Livre, e o grupo 902834-902839 = pai 9028).
    SKU sem esse padrao (curto demais ou nao-numerico) e seu proprio grupo."""
    sku = str(sku).strip()
    if len(sku) > 2 and sku[:-2].isdigit() and sku[-2:].isdigit():
        return sku[:-2]
    return sku


def _marketplace_generico(canal: str) -> str:
    """Agrupa os canais (meli_conta_1..4, shopee_1/2, etc.) pelo MARKETPLACE
    em si - pra graficos onde nao interessa qual conta/CNPJ especifico
    vendeu, so o marketplace (ex.: "Meli" junta as 4 contas do Mercado
    Livre num so fatia)."""
    canal = str(canal)
    if canal.startswith("meli_conta"):
        return "Mercado Livre"
    if canal.startswith("shopee"):
        return "Shopee"
    if canal == "tiktok_shop":
        return "TikTok Shop"
    return canal.capitalize()


def _nome_conta(canal: str) -> str:
    """Nome legivel da conta/canal bruto pra tabela detalhada (ex.:
    "meli_conta_1" -> "Meli Conta 1")."""
    return str(canal).replace("_", " ").title()


def expandir_por_codigo_pai(registros: list[dict]) -> list[dict]:
    """Custo nao muda entre tamanhos do mesmo produto - preencher o custo de
    UM SKU aplica automaticamente o mesmo custo a todos os SKUs irmaos (mesmo
    codigo_pai) que ja apareceram em alguma venda, mesmo que nao estejam na
    lista de pendentes agora (podem ja ter outro custo, possivelmente errado,
    ou nunca terem sido marcados como pendentes)."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    expandido = {str(r["sku"]): r["custo"] for r in registros}
    for registro in registros:
        pai = _codigo_pai(registro["sku"])
        resp = requests.get(
            f"{url}/rest/v1/margin_monitor_itens",
            params={"select": "sku", "sku": f"like.{pai}*"},
            headers=headers,
            timeout=15,
        )
        resp.raise_for_status()
        for linha in resp.json():
            sku_irmao = linha["sku"]
            if _codigo_pai(sku_irmao) == pai:
                expandido.setdefault(sku_irmao, registro["custo"])

    return [{"sku": sku, "custo": custo} for sku, custo in expandido.items()]


def salvar_custos_no_supabase(registros: list[dict]) -> None:
    """Upsert em margin_monitor_custos - usa a mesma chave anon do
    dashboard (a tabela permite escrita por essa chave, ver
    supabase_schema_custos.sql). monitor.py le isso no proximo ciclo."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    resp = requests.post(
        f"{url}/rest/v1/margin_monitor_custos?on_conflict=sku",
        json=registros,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        },
        timeout=15,
    )
    resp.raise_for_status()


def salvar_categorias_no_supabase(registros: list[dict]) -> None:
    """Upsert em margin_monitor_categorias pela chave anon - so pra
    classificacao MANUAL feita no dashboard (a API do Meli continua
    classificando automaticamente via categoria_produto.py, com a service
    role - ver supabase_schema_categorias_escrita.sql pra liberar essa
    escrita adicional pra chave anon). Cada registro: {"codigo_pai": ...,
    "categoria": ...}."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    resp = requests.post(
        f"{url}/rest/v1/margin_monitor_categorias?on_conflict=codigo_pai",
        json=registros,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        },
        timeout=15,
    )
    resp.raise_for_status()


def _fmt_moeda(valor: float) -> str:
    return f"R$ {valor:,.2f}".replace(",", "@").replace(".", ",").replace("@", ".")


_CORES_MARKETPLACE = {
    "Mercado Livre": "#FFE600",  # amarelo da marca
    "Shopee": "#EE4D2D",         # laranja da marca
    "Amazon": "#146EB4",         # azul da marca
    "TikTok Shop": "#25F4EE",    # ciano da marca
}
_PALETA_EXTRA = ["#4C78A8", "#72B7B2", "#54A24B", "#B279A2", "#F58518", "#9D755D"]


def _cores_para_categorias(categorias: list[str]) -> alt.Scale:
    """Cores fixas pros marketplaces conhecidos (senao Meli/Shopee/Amazon
    saiam todos em tons de azul do esquema padrao do Altair, dificeis de
    distinguir a olho) - categoria desconhecida cai numa paleta extra."""
    dominio, cores, i = [], [], 0
    for cat in categorias:
        dominio.append(cat)
        if cat in _CORES_MARKETPLACE:
            cores.append(_CORES_MARKETPLACE[cat])
        else:
            cores.append(_PALETA_EXTRA[i % len(_PALETA_EXTRA)])
            i += 1
    return alt.Scale(domain=dominio, range=cores)


def _abreviar_numero(v: float) -> str:
    """3521.8 -> "3,5k" - formato compacto pra caber maior na fatia da
    pizza (o detalhe exato fica so no tooltip, ao passar o mouse)."""
    sinal = "-" if v < 0 else ""
    v = abs(v)
    if v >= 1_000_000:
        texto = f"{v / 1_000_000:.1f}mi"
    elif v >= 1_000:
        texto = f"{v / 1_000:.1f}k"
    else:
        texto = f"{v:.0f}"
    return sinal + texto.replace(".", ",")


def _grafico_pizza(
    df: pd.DataFrame,
    campo_categoria: str,
    campo_valor: str,
    titulo: str,
    cores: alt.Scale | None = None,
    eh_moeda: bool = True,
):
    """Grafico de pizza via Altair (ja vem junto com o Streamlit, nao
    precisa de dependencia nova) - st.bar_chart/st.altair_chart nativos do
    Streamlit nao tem tipo pizza. Fatia mostra so o essencial, resumido e
    sem "R$" (formato "3,5k (44%)") pra caber maior e ler melhor de longe;
    o valor exato (R$ ou nº de pedidos) fica no tooltip ao passar o mouse."""
    df = df.copy()
    total = df[campo_valor].sum()

    def _pct(v: float) -> float:
        return (v / total * 100) if total else 0.0

    if eh_moeda:
        df["_rotulo_curto"] = df[campo_valor].apply(lambda v: f"{_abreviar_numero(v)} ({_pct(v):.0f}%)")
        df["_rotulo_completo"] = df[campo_valor].apply(lambda v: f"{_fmt_moeda(v)} ({_pct(v):.0f}%)")
    else:
        df["_rotulo_curto"] = df[campo_valor].apply(lambda v: f"{v:.0f} ({_pct(v):.0f}%)")
        df["_rotulo_completo"] = df[campo_valor].apply(lambda v: f"{v:.0f} pedido(s) ({_pct(v):.0f}%)")

    cor_encoding = (
        alt.Color(f"{campo_categoria}:N", legend=alt.Legend(title=titulo), scale=cores)
        if cores is not None
        else alt.Color(f"{campo_categoria}:N", legend=alt.Legend(title=titulo))
    )
    base = alt.Chart(df).encode(
        theta=alt.Theta(f"{campo_valor}:Q", stack=True),
        color=cor_encoding,
        tooltip=[
            alt.Tooltip(f"{campo_categoria}:N", title=titulo),
            alt.Tooltip("_rotulo_completo:N", title="Valor"),
        ],
    )
    arco = base.mark_arc(outerRadius=160)
    texto = base.mark_text(
        radius=112, size=16, font="Arial", fontWeight="bold", color="white", stroke="black", strokeWidth=1.1
    ).encode(text="_rotulo_curto:N")
    return (arco + texto).properties(height=420)


_GOLD = "#D9B559"
_GOLD_SOFT = "#8A7434"
_VERDE = "#3FBF6F"
_VERMELHO = "#E5484D"


def _grafico_barra_margem_pct(df: pd.DataFrame, campo_categoria: str, campo_pct: str, titulo: str):
    """Margem % (margem ÷ receita) por grupo - de propósito NÃO é pizza:
    cada marketplace/categoria tem a SUA PRÓPRIA margem %, uma taxa
    independente, não uma fatia de um total que soma 100% (diferente do
    "% do total" que as pizzas de cima mostram). Barra horizontal, verde
    quando positiva e vermelha quando negativa, com o valor escrito na
    ponta - o jeito mais direto de comparar taxas entre poucos grupos."""
    df = df.copy()
    df["_status"] = df[campo_pct].apply(lambda v: "Positiva" if v >= 0 else "Negativa")
    df["_rotulo"] = df[campo_pct].apply(lambda v: f"{v:.1f}%")

    base = alt.Chart(df).encode(
        y=alt.Y(f"{campo_categoria}:N", sort="-x", title=None),
        x=alt.X(f"{campo_pct}:Q", title="Margem % (margem ÷ receita)"),
        color=alt.Color(
            "_status:N",
            scale=alt.Scale(domain=["Positiva", "Negativa"], range=[_VERDE, _VERMELHO]),
            legend=None,
        ),
        tooltip=[
            alt.Tooltip(f"{campo_categoria}:N", title=titulo),
            alt.Tooltip(f"{campo_pct}:Q", title="Margem %", format=".1f"),
        ],
    )
    barras = base.mark_bar(size=28)
    texto_pos = (
        base.transform_filter(alt.datum[campo_pct] >= 0)
        .mark_text(align="left", dx=5, color="white", fontWeight="bold")
        .encode(text="_rotulo:N")
    )
    texto_neg = (
        base.transform_filter(alt.datum[campo_pct] < 0)
        .mark_text(align="right", dx=-5, color="white", fontWeight="bold")
        .encode(text="_rotulo:N")
    )
    altura = max(140, 55 * len(df))
    return (barras + texto_pos + texto_neg).properties(height=altura)


def _injetar_tema_amo():
    """Skin preto/dourado do Grupo Amo por cima do tema 'dark' base do
    Streamlit (.streamlit/config.toml) - fontes (Baloo 2 pros títulos/
    números grandes, Manrope pro resto) + cartões de indicador (._kpi_card,
    verde quando o número é bom, vermelho piscando quando é ruim - mesmo
    padrão do alerta de "vendas abaixo do custo") + acento dourado nas
    abas. So cor/tipografia/polimento visual - layout e estrutura das
    telas continuam os mesmos."""
    st.markdown(
        f"""
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Baloo+2:wght@600;700;800&family=Manrope:wght@400;500;600;700&display=swap');
        html, body, [class*="css"] {{ font-family: "Manrope", ui-sans-serif, system-ui, sans-serif; }}
        h1, h2, h3 {{ font-family: "Baloo 2", "Manrope", sans-serif !important; }}

        [data-testid="stAppViewContainer"] {{
            background-image:
                radial-gradient(circle at 10% 0%, rgba(217,181,89,0.06), transparent 40%),
                radial-gradient(circle at 100% 100%, rgba(217,181,89,0.05), transparent 45%);
        }}

        .stTabs [data-baseweb="tab-list"] {{ gap: 4px; }}
        .stTabs [aria-selected="true"] {{ color: {_GOLD} !important; }}
        .stTabs [data-baseweb="tab-highlight"] {{ background-color: {_GOLD} !important; }}

        .kpi-card {{
            border-radius: 14px; padding: 14px 16px; margin-bottom: 8px;
            border: 1px solid rgba(217, 181, 89, 0.18); height: 100%;
            background-color: rgba(255, 255, 255, 0.02);
        }}
        .kpi-title {{ font-size: 0.80rem; font-weight: 600; opacity: 0.6; margin-bottom: 4px; }}
        .kpi-value {{ font-family: "Baloo 2", sans-serif; font-size: 1.7rem; font-weight: 700; line-height: 1.15; }}
        .kpi-sub {{ font-size: 0.78rem; margin-top: 4px; opacity: 0.9; }}
        .kpi-neutral .kpi-value {{ color: {_GOLD}; }}
        .kpi-green {{ background-color: rgba(63, 191, 111, 0.12); border-color: rgba(63, 191, 111, 0.35); }}
        .kpi-green .kpi-value, .kpi-green .kpi-sub {{ color: {_VERDE}; }}
        .kpi-red-blink {{
            background-color: rgba(229, 72, 77, 0.12); border-color: rgba(229, 72, 77, 0.4);
            animation: kpi_piscar 1.1s infinite;
        }}
        .kpi-red-blink .kpi-value, .kpi-red-blink .kpi-sub {{ color: {_VERMELHO}; }}
        @keyframes kpi_piscar {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.55; }} }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _kpi_card(titulo: str, valor: str, status: str = "neutral", sub: str | None = None):
    """status: 'green' (bom/positivo) | 'red' (ruim/negativo, pisca) | 'neutral' (informativo)."""
    classe = {"green": "kpi-green", "red": "kpi-red-blink", "neutral": "kpi-neutral"}[status]
    sub_html = f'<div class="kpi-sub">{sub}</div>' if sub else ""
    st.markdown(
        f'<div class="kpi-card {classe}"><div class="kpi-title">{titulo}</div>'
        f'<div class="kpi-value">{valor}</div>{sub_html}</div>',
        unsafe_allow_html=True,
    )


# ----------------------------------------------------------------------
# Metas (faturamento/margem POR MES E POR CANAL - a mistura entre canais e
# uma decisao estrategica do time, ex.: "crescer Amazon, manter Shoppe 1",
# nao algo que da pra calcular olhando historico. A divisao por DIA dentro
# do mes/canal ja e automatica, via sazonalidade propria de cada canal.
# Hiper Meta e um segundo nivel, mais agressivo, que a planilha de
# referencia do time ja usa.)
# ----------------------------------------------------------------------

def carregar_metas() -> dict:
    """{mes (date, dia 1): {canal: {"meta_faturamento":..., "hiper_meta_faturamento":..., "meta_margem_pct":...}}}"""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_metas",
        params={"select": "mes,canal,meta_faturamento,hiper_meta_faturamento,meta_margem_pct"},
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        timeout=15,
    )
    resp.raise_for_status()
    metas: dict = {}
    for r in resp.json():
        mes = pd.to_datetime(r["mes"]).date()
        metas.setdefault(mes, {})[r["canal"]] = r
    return metas


def salvar_metas_canal(mes: date, registros: list[dict]) -> None:
    """`registros`: [{"canal":..., "meta_faturamento":..., "hiper_meta_faturamento":..., "meta_margem_pct":...}, ...]"""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    payload = [
        {
            "mes": mes.isoformat(),
            "canal": r["canal"],
            "meta_faturamento": r["meta_faturamento"],
            "hiper_meta_faturamento": r.get("hiper_meta_faturamento"),
            "meta_margem_pct": r["meta_margem_pct"],
            "atualizado_em": pd.Timestamp.utcnow().isoformat(),
        }
        for r in registros
    ]
    resp = requests.post(
        f"{url}/rest/v1/margin_monitor_metas?on_conflict=mes,canal",
        json=payload,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        },
        timeout=15,
    )
    resp.raise_for_status()


def calcular_indices_dia_semana(pedidos_hist: pd.DataFrame, janela_dias: int = 90) -> dict[int, float]:
    """Sazonalidade por dia da semana (0=segunda...6=domingo): media de
    faturamento de cada dia da semana nos ultimos `janela_dias`, normalizada
    pela media geral. Indice 1.0 = dia tipico; 1.3 = 30% acima da media.
    Mesmo metodo da planilha de metas de referencia do time ("Índices por
    dia da semana calculados sobre os dias com dado verificado")."""
    limite = pd.Timestamp(_hoje_brasilia() - timedelta(days=janela_dias))
    hist = pedidos_hist[pedidos_hist["data_pedido_dt"] >= limite]
    if hist.empty:
        return {i: 1.0 for i in range(7)}

    por_data = hist.groupby(hist["data_pedido_dt"].dt.date)["valor_venda_efetivo"].sum()
    por_data.index = pd.to_datetime(por_data.index)
    media_por_dia_semana = por_data.groupby(por_data.index.dayofweek).mean()
    media_geral = media_por_dia_semana.mean()
    if not media_geral:
        return {i: 1.0 for i in range(7)}

    indices = (media_por_dia_semana / media_geral).to_dict()
    return {i: indices.get(i, 1.0) for i in range(7)}


def calcular_indices_por_canal(pedidos_hist: pd.DataFrame, canais: list[str], janela_dias: int = 90) -> dict[str, dict[int, float]]:
    """Sazonalidade calculada SEPARADAMENTE por canal - cada marketplace tem
    seu proprio padrao de dia da semana (ex.: Shopee pode ter pico em dia de
    campanha diferente do Mercado Livre)."""
    return {
        canal: calcular_indices_dia_semana(pedidos_hist[pedidos_hist["canal"] == canal], janela_dias)
        for canal in canais
    }


def calcular_mix_canal(pedidos_hist: pd.DataFrame, canais: list[str], janela_dias: int = 90) -> dict[str, float]:
    """Participação (0 a 1) de cada canal no faturamento dos últimos
    `janela_dias` - usado só pra PRE-PREENCHER a meta por canal a partir de
    1 meta total (ponto de partida a partir do histórico real de vendas);
    o time ainda pode ajustar linha a linha depois pra refletir decisão
    estratégica (ex.: crescer um canal de propósito)."""
    limite = pd.Timestamp(_hoje_brasilia() - timedelta(days=janela_dias))
    hist = pedidos_hist[(pedidos_hist["data_pedido_dt"] >= limite) & (pedidos_hist["canal"].isin(canais))]
    if hist.empty:
        return {canal: 1 / len(canais) for canal in canais} if canais else {}
    por_canal = hist.groupby("canal")["valor_venda_efetivo"].sum()
    total = por_canal.sum()
    if not total:
        return {canal: 1 / len(canais) for canal in canais} if canais else {}
    return {canal: por_canal.get(canal, 0.0) / total for canal in canais}


def _dias_do_mes(mes: date) -> list[date]:
    proximo = date(mes.year + 1, 1, 1) if mes.month == 12 else date(mes.year, mes.month + 1, 1)
    dias, d = [], mes
    while d < proximo:
        dias.append(d)
        d += timedelta(days=1)
    return dias


def _meses_no_intervalo(data_inicio: date, data_fim: date) -> list[date]:
    meses, atual = [], data_inicio.replace(day=1)
    while atual <= data_fim:
        meses.append(atual)
        atual = date(atual.year + 1, 1, 1) if atual.month == 12 else date(atual.year, atual.month + 1, 1)
    return meses


def calcular_meta_periodo(
    data_inicio: date, data_fim: date, metas_por_mes: dict, indices_por_canal: dict
) -> tuple[float, float, bool]:
    """Soma a meta de TODOS os canais, cada um repartido pelos dias do
    periodo pedido proporcional ao indice de sazonalidade proprio daquele
    canal. Retorna (meta_faturamento, meta_margem_r$, tem_mes_sem_meta)."""
    total_fat = 0.0
    total_margem = 0.0
    faltando = False
    for mes in _meses_no_intervalo(data_inicio, data_fim):
        metas_canais = metas_por_mes.get(mes)
        if not metas_canais:
            faltando = True
            continue
        dias_mes = _dias_do_mes(mes)
        for canal, meta_canal in metas_canais.items():
            indices_canal = indices_por_canal.get(canal) or {i: 1.0 for i in range(7)}
            soma_pesos_mes = sum(indices_canal[d.weekday()] for d in dias_mes)
            if not soma_pesos_mes:
                continue
            for d in dias_mes:
                if data_inicio <= d <= data_fim:
                    peso_dia = indices_canal[d.weekday()] / soma_pesos_mes
                    meta_dia_fat = (meta_canal.get("meta_faturamento") or 0.0) * peso_dia
                    total_fat += meta_dia_fat
                    total_margem += meta_dia_fat * (meta_canal.get("meta_margem_pct") or 0.0) / 100
    return round(total_fat, 2), round(total_margem, 2), faltando


def calcular_projecao_mes(
    pedidos_hist: pd.DataFrame,
    mes: date,
    metas_canais: dict | None,
    indices_por_canal: dict,
    campo: str = "valor_venda_efetivo",
    campo_meta: str = "meta_faturamento",
) -> tuple[float | None, float | None]:
    """Projeta o MES INTEIRO (nao so o periodo filtrado na sidebar) pra
    qualquer coluna numerica de `pedidos_hist` (faturamento via
    "valor_venda_efetivo", margem via "margem_contribuicao"), canal por
    canal: calcula quanto cada "unidade de peso de sazonalidade" daquele
    canal valeu em R$ nos dias ja passados do mes, e aplica esse mesmo valor
    aos dias que faltam - depois soma todos os canais. `campo_meta` escolhe
    a meta de comparacao: "meta_faturamento"/"hiper_meta_faturamento" (ja
    e um valor em R$) ou "meta_margem_valor" (derivado aqui como
    meta_faturamento * meta_margem_pct / 100, ja que o cadastro so guarda a
    margem em %, nao em R$). Retorna (projecao_r$, pct_da_meta) - qualquer
    um pode vir None se nao houver dado/meta suficiente."""
    hoje = _hoje_brasilia()
    dias_mes = _dias_do_mes(mes)
    dias_passados = [d for d in dias_mes if d <= hoje]
    dias_futuros = [d for d in dias_mes if d > hoje]
    if not dias_passados:
        return None, None

    pedidos_mes = pedidos_hist[
        (pedidos_hist["data_pedido_dt"].dt.date >= dias_mes[0])
        & (pedidos_hist["data_pedido_dt"].dt.date <= min(hoje, dias_mes[-1]))
    ]
    if pedidos_mes.empty:
        return None, None

    projecao_total = 0.0
    for canal, grupo in pedidos_mes.groupby("canal"):
        indices_canal = indices_por_canal.get(canal) or {i: 1.0 for i in range(7)}
        soma_pesos_passados = sum(indices_canal[d.weekday()] for d in dias_passados)
        soma_pesos_futuros = sum(indices_canal[d.weekday()] for d in dias_futuros)
        if not soma_pesos_passados:
            continue
        realizado_canal = grupo[campo].sum()
        valor_por_peso = realizado_canal / soma_pesos_passados
        projecao_total += realizado_canal + valor_por_peso * soma_pesos_futuros

    pct_meta = None
    if metas_canais:
        if campo_meta == "meta_margem_valor":
            meta_total = sum(
                (m.get("meta_faturamento") or 0.0) * (m.get("meta_margem_pct") or 0.0) / 100
                for m in metas_canais.values()
            )
        else:
            meta_total = sum(m.get(campo_meta) or 0.0 for m in metas_canais.values())
        if meta_total:
            pct_meta = round(projecao_total / meta_total * 100, 1)

    return round(projecao_total, 2), pct_meta


_DIAS_SEMANA_PT = [
    "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
    "sexta-feira", "sábado", "domingo",
]


def montar_relatorio_diario(
    pedidos_hist: pd.DataFrame, mes: date, metas_canais: dict, indices_por_canal: dict, canais_ordem: list[str]
) -> pd.DataFrame:
    """Reconstroi a planilha de metas diaria (1 linha por dia+canal, mais
    uma linha de total do dia) 100% a partir do Supabase - substitui o
    preenchimento manual de Realizado/Pedidos/Tkmedio/Gap/Acumulados."""
    dias_mes = _dias_do_mes(mes)
    hoje = _hoje_brasilia()
    pedidos_mes = pedidos_hist[
        (pedidos_hist["data_pedido_dt"].dt.date >= dias_mes[0]) & (pedidos_hist["data_pedido_dt"].dt.date <= dias_mes[-1])
    ]

    # Projecao do mes inteiro por canal (um valor so, repetido em todas as
    # linhas daquele canal - nao recalcula "como estava visto daquele dia",
    # so o que da pra saber HOJE).
    projecao_por_canal: dict[str, float] = {}
    for canal in canais_ordem:
        proj, _ = calcular_projecao_mes(pedidos_hist, mes, {canal: metas_canais[canal]} if canal in metas_canais else None, indices_por_canal)
        projecao_por_canal[canal] = proj

    linhas = []
    acumulado = {canal: {"meta": 0.0, "hiper": 0.0, "realizado": 0.0} for canal in canais_ordem}

    for i, dia in enumerate(dias_mes, start=1):
        pedidos_dia = pedidos_mes[pedidos_mes["data_pedido_dt"].dt.date == dia]
        tot = {"meta": 0.0, "hiper": 0.0, "realizado": 0.0, "pedidos": 0}

        for canal in canais_ordem:
            meta_canal = metas_canais.get(canal, {})
            indices_canal = indices_por_canal.get(canal) or {i: 1.0 for i in range(7)}
            soma_pesos_mes = sum(indices_canal[d.weekday()] for d in dias_mes) or 1.0
            peso_dia = indices_canal[dia.weekday()] / soma_pesos_mes

            meta_dia = (meta_canal.get("meta_faturamento") or 0.0) * peso_dia
            hiper_dia = (meta_canal.get("hiper_meta_faturamento") or 0.0) * peso_dia

            pedidos_canal_dia = pedidos_dia[pedidos_dia["canal"] == canal]
            realizado_dia = pedidos_canal_dia["valor_venda_efetivo"].sum()
            n_pedidos = len(pedidos_canal_dia)

            acumulado[canal]["meta"] += meta_dia
            acumulado[canal]["hiper"] += hiper_dia
            if dia <= hoje:
                acumulado[canal]["realizado"] += realizado_dia

            linhas.append(
                {
                    "dia": i,
                    "data": dia.strftime("%d/%m"),
                    "dia_semana": _DIAS_SEMANA_PT[dia.weekday()],
                    "canal": canal,
                    "meta": round(meta_dia, 2),
                    "hiper_meta": round(hiper_dia, 2),
                    "realizado": round(realizado_dia, 2) if dia <= hoje else None,
                    "gap": round(realizado_dia - meta_dia, 2) if dia <= hoje else None,
                    "pedidos": n_pedidos if dia <= hoje else None,
                    "tkmedio": round(realizado_dia / n_pedidos, 2) if (dia <= hoje and n_pedidos) else None,
                    "projeção": round(projecao_por_canal.get(canal), 2) if projecao_por_canal.get(canal) is not None else None,
                    "gap_acumulado": round(acumulado[canal]["realizado"] - acumulado[canal]["meta"], 2) if dia <= hoje else None,
                    "acumulado_meta": round(acumulado[canal]["meta"], 2),
                    "acumulado_hiper_meta": round(acumulado[canal]["hiper"], 2),
                    "acumulado_realizado": round(acumulado[canal]["realizado"], 2) if dia <= hoje else None,
                }
            )

            tot["meta"] += meta_dia
            tot["hiper"] += hiper_dia
            tot["realizado"] += realizado_dia
            tot["pedidos"] += n_pedidos

        acumulado_meta_total = sum(a["meta"] for a in acumulado.values())
        acumulado_hiper_total = sum(a["hiper"] for a in acumulado.values())
        acumulado_realizado_total = sum(a["realizado"] for a in acumulado.values())
        linhas.append(
            {
                "dia": i,
                "data": dia.strftime("%d/%m"),
                "dia_semana": _DIAS_SEMANA_PT[dia.weekday()],
                "canal": "TOTAL DO DIA",
                "meta": round(tot["meta"], 2),
                "hiper_meta": round(tot["hiper"], 2),
                "realizado": round(tot["realizado"], 2) if dia <= hoje else None,
                "gap": round(tot["realizado"] - tot["meta"], 2) if dia <= hoje else None,
                "pedidos": tot["pedidos"] if dia <= hoje else None,
                "tkmedio": round(tot["realizado"] / tot["pedidos"], 2) if (dia <= hoje and tot["pedidos"]) else None,
                "projeção": round(sum(v for v in projecao_por_canal.values() if v is not None), 2),
                "gap_acumulado": round(acumulado_realizado_total - acumulado_meta_total, 2) if dia <= hoje else None,
                "acumulado_meta": round(acumulado_meta_total, 2),
                "acumulado_hiper_meta": round(acumulado_hiper_total, 2),
                "acumulado_realizado": round(acumulado_realizado_total, 2) if dia <= hoje else None,
            }
        )

    return pd.DataFrame(linhas)


_injetar_tema_amo()
st.title("📊 Margem de contribuição — Grupo Amo")

_LIMIAR_ATRASO_MIN = 20  # ciclo roda a cada 15min "de calendario" - ver monitor.yml
_LIMIAR_CRITICO_MIN = 60


def obter_checkpoints() -> pd.DataFrame:
    """Le margin_monitor_checkpoint (1 linha por conta Tiny com a hora da
    ultima sincronizacao bem-sucedida do monitor) - so pra mostrar "ultima
    atualizacao" no topo do dashboard, nao entra em nenhum calculo de
    margem/faturamento. Tabela tem RLS travada por padrao (so service role)
    - precisa da policy de SELECT pra anon em supabase_schema_checkpoint_leitura.sql."""
    url = _config("SUPABASE_URL").rstrip("/")
    key = _config("SUPABASE_ANON_KEY")
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_checkpoint",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        params={"select": "*"},
        timeout=15,
    )
    resp.raise_for_status()
    return pd.DataFrame(resp.json())


col_status, col_botao = st.columns([5, 1])
with col_status:
    try:
        checkpoints = obter_checkpoints()
    except Exception:
        checkpoints = None
    if checkpoints is None:
        st.caption("⚪ Não foi possível checar a última sincronização.")
    elif checkpoints.empty:
        st.caption("⚪ Sem dado de sincronização ainda - a policy de leitura foi cadastrada? Ver supabase_schema_checkpoint_leitura.sql.")
    else:
        checkpoints["quando"] = pd.to_datetime(checkpoints["ultima_busca_iso"], utc=True)
        mais_antigo = checkpoints["quando"].min()
        minutos_atras = (pd.Timestamp.now(tz="UTC") - mais_antigo).total_seconds() / 60
        if minutos_atras < _LIMIAR_ATRASO_MIN:
            cor, rotulo = "🟢", "em dia"
        elif minutos_atras < _LIMIAR_CRITICO_MIN:
            cor, rotulo = "🟡", "atrasando"
        else:
            cor, rotulo = "🔴", "atrasado"
        tempo_fmt = f"há {int(minutos_atras)} min" if minutos_atras < 60 else f"há {minutos_atras / 60:.1f}h"
        with st.expander(f"{cor} Última sincronização: {tempo_fmt} ({rotulo}) - detalhar por conta"):
            for _, linha in checkpoints.sort_values("quando").iterrows():
                hora_brt = (linha["quando"] - pd.Timedelta(hours=3)).strftime("%d/%m %H:%M")
                st.caption(f"{linha['conta_tiny']}: {hora_brt} (horário de Brasília)")
with col_botao:
    if st.button("🔄 Atualizar", help="Limpa o cache do dashboard e relê o Supabase agora (o cache normal dura 5min)."):
        st.cache_data.clear()
        st.rerun()

try:
    pedidos = carregar_tabela("margin_monitor_pedidos")
    itens = carregar_tabela("margin_monitor_itens")
except Exception as e:
    st.error(f"Falha ao conectar no Supabase: {e}")
    st.stop()

if pedidos.empty:
    st.info("Nenhum pedido no banco ainda. O monitor.py precisa rodar pelo menos 1 ciclo.")
    st.stop()

pedidos["data_pedido_dt"] = pd.to_datetime(pedidos["data_pedido"], format="%d/%m/%Y", errors="coerce")
itens["data_pedido_dt"] = pd.to_datetime(itens["data_pedido"], format="%d/%m/%Y", errors="coerce")

# valor_venda (bruto) e a base certa pra comparar com "Realizado" de
# relatorios externos - confirmado comparando pedido a pedido contra a
# planilha de metas do time (2026-09-19): receita liquida so bate pros
# canais que nao sao Mercado Livre. Pedidos antigos sem valor_venda gravado
# caem pra receita (aproximacao - ver dashboard, aba Vendas).
if "valor_venda" not in pedidos.columns:
    pedidos["valor_venda"] = None
pedidos["valor_venda_efetivo"] = pedidos["valor_venda"].fillna(pedidos["receita"])

# ----------------------------------------------------------------------
# Filtros (sidebar)
# ----------------------------------------------------------------------

st.sidebar.header("Filtros")

datas_validas = pedidos["data_pedido_dt"].dropna()
data_min_dados = datas_validas.min().date() if not datas_validas.empty else _hoje_brasilia()
data_max_dados = datas_validas.max().date() if not datas_validas.empty else _hoje_brasilia()

hoje = _hoje_brasilia()
hoje_no_intervalo = min(max(hoje, data_min_dados), data_max_dados)
opcoes_periodo = {
    "Hoje": (hoje, hoje),
    "Ontem": (hoje - timedelta(days=1), hoje - timedelta(days=1)),
    "Últimos 7 dias": (hoje - timedelta(days=6), hoje),
    "Últimos 30 dias": (hoje - timedelta(days=29), hoje),
    "Este mês": (hoje.replace(day=1), hoje),
    "Tudo": (data_min_dados, data_max_dados),
    "Data específica": None,
    "Intervalo personalizado": None,
}
escolha_periodo = st.sidebar.selectbox("Período", list(opcoes_periodo.keys()), index=0)

if escolha_periodo == "Data específica":
    dia_escolhido = st.sidebar.date_input(
        "Qual dia?", value=hoje_no_intervalo, min_value=data_min_dados, max_value=data_max_dados
    )
    data_inicio = data_fim = dia_escolhido
elif escolha_periodo == "Intervalo personalizado":
    periodo = st.sidebar.date_input(
        "Escolha o intervalo",
        value=(data_min_dados, data_max_dados),
        min_value=data_min_dados,
        max_value=data_max_dados,
    )
    if isinstance(periodo, tuple) and len(periodo) == 2:
        data_inicio, data_fim = periodo
    else:
        data_inicio, data_fim = data_min_dados, data_max_dados
else:
    data_inicio, data_fim = opcoes_periodo[escolha_periodo]

contas_disponiveis = sorted(pedidos["conta_tiny"].dropna().unique())
canais_disponiveis = sorted(pedidos["canal"].dropna().unique())
contas_selecionadas = st.sidebar.multiselect("Conta Tiny", contas_disponiveis, default=contas_disponiveis)
canais_selecionados = st.sidebar.multiselect("Canal (marketplace/conta)", canais_disponiveis, default=canais_disponiveis)

so_negativos = st.sidebar.checkbox("Só pedidos com margem negativa", value=False)
so_custo_ausente = st.sidebar.checkbox("Só com custo ausente", value=False)

pedidos_f = pedidos[pedidos["conta_tiny"].isin(contas_selecionadas) & pedidos["canal"].isin(canais_selecionados)]
itens_f = itens[itens["conta_tiny"].isin(contas_selecionadas) & itens["canal"].isin(canais_selecionados)]

pedidos_f = pedidos_f[
    (pedidos_f["data_pedido_dt"].dt.date >= data_inicio) & (pedidos_f["data_pedido_dt"].dt.date <= data_fim)
]
itens_f = itens_f[(itens_f["data_pedido_dt"].dt.date >= data_inicio) & (itens_f["data_pedido_dt"].dt.date <= data_fim)]

if so_negativos:
    pedidos_f = pedidos_f[pedidos_f["margem_contribuicao"] < 0]
if so_custo_ausente:
    pedidos_f = pedidos_f[pedidos_f["custo_ausente"] == True]  # noqa: E712

rotulo_periodo = (
    data_inicio.strftime("%d/%m/%Y")
    if data_inicio == data_fim
    else f"{data_inicio.strftime('%d/%m/%Y')} a {data_fim.strftime('%d/%m/%Y')}"
)
st.caption(f"Período: **{rotulo_periodo}** · {len(pedidos_f)} pedido(s)")

if pedidos_f.empty:
    st.info(f"Nenhum pedido no período selecionado ({rotulo_periodo}). Tente outro período no filtro ao lado.")
    st.stop()

# ----------------------------------------------------------------------
# Abas
# ----------------------------------------------------------------------

aba_visao, aba_saude, aba_metas, aba_produtos, aba_custos, aba_vendas, aba_ads_ml, aba_ads_shopee, aba_pausados, aba_precos = st.tabs(
    ["📈 Visão geral", "🩺 Saúde das contas", "📅 Metas diárias", "📦 Produtos", "⚠️ Custos pendentes", "🧾 Vendas",
     "📢 Ads Mercado Livre", "📢 Ads Shopee", "⏸️ Anúncios pausados", "🧮 Calculadora de preços"]
)

canais_todos = sorted(pedidos["canal"].dropna().unique())

# ---- Visão geral -------------------------------------------------------
with aba_visao:
    # -- Meta do mes: cadastro (por canal) + comparativo com o realizado --
    try:
        metas_por_mes = carregar_metas()
    except Exception:
        metas_por_mes = {}

    with st.expander("🎯 Meta do mês (por canal, faturamento + margem)"):
        mes_config = st.date_input(
            "Configurar meta de qual mês?", value=_hoje_brasilia().replace(day=1), format="DD/MM/YYYY", key="mes_config_visao"
        ).replace(day=1)
        metas_existentes = metas_por_mes.get(mes_config, {})
        chave_autofill = f"metas_autofill_{mes_config.isoformat()}"

        st.markdown("**Preencher a partir de 1 meta total** (opcional - divide pelo mix histórico de canal dos últimos 90 dias)")
        ct1, ct2, ct3, ct4 = st.columns([2, 2, 1.5, 1.5])
        meta_total_input = ct1.number_input("Meta TOTAL do mês (R$)", min_value=0.0, step=1000.0, key=f"meta_total_{mes_config}")
        hiper_total_input = ct2.number_input("Hiper Meta TOTAL (R$)", min_value=0.0, step=1000.0, key=f"hiper_total_{mes_config}")
        margem_geral_input = ct3.number_input(
            "Margem geral (%)", min_value=0.0, max_value=100.0, step=0.5, value=15.0, key=f"margem_geral_{mes_config}"
        )
        ct4.write("")
        ct4.write("")
        if ct4.button("🔄 Dividir por canal"):
            mix = calcular_mix_canal(pedidos, canais_todos)
            st.session_state[chave_autofill] = {
                canal: {
                    "meta_faturamento": round(meta_total_input * mix.get(canal, 0.0), 2),
                    "hiper_meta_faturamento": round(hiper_total_input * mix.get(canal, 0.0), 2),
                    "meta_margem_pct": margem_geral_input,
                }
                for canal in canais_todos
            }
            st.rerun()

        fonte_metas = st.session_state.get(chave_autofill) or metas_existentes
        tabela_metas = pd.DataFrame(
            [
                {
                    "canal": canal,
                    "meta_faturamento": float(fonte_metas.get(canal, {}).get("meta_faturamento") or 0.0),
                    "hiper_meta_faturamento": float(fonte_metas.get(canal, {}).get("hiper_meta_faturamento") or 0.0),
                    "meta_margem_pct": float(fonte_metas.get(canal, {}).get("meta_margem_pct") or 15.0),
                }
                for canal in canais_todos
            ]
        )
        st.caption(
            "'Dividir por canal' usa o histórico só como PONTO DE PARTIDA - ajuste linha a linha se quiser "
            "crescer/reduzir algum canal de propósito antes de salvar. A divisão por DIA dentro do mês "
            "(dentro de cada canal) é sempre automática, proporcional a como aquele canal costuma vender "
            "por dia da semana."
        )
        metas_editadas = st.data_editor(
            tabela_metas,
            hide_index=True,
            use_container_width=True,
            column_config={
                "canal": st.column_config.TextColumn("Canal", disabled=True),
                "meta_faturamento": st.column_config.NumberColumn("Meta (R$)", min_value=0.0, step=100.0),
                "hiper_meta_faturamento": st.column_config.NumberColumn("Hiper Meta (R$)", min_value=0.0, step=100.0),
                "meta_margem_pct": st.column_config.NumberColumn("Meta de margem (%)", min_value=0.0, max_value=100.0, step=0.5),
            },
            key="editor_metas_visao",
        )
        if st.button("💾 Salvar metas do mês"):
            try:
                registros = metas_editadas.to_dict("records")
                salvar_metas_canal(mes_config, registros)
                st.session_state.pop(chave_autofill, None)
                st.success(f"Metas de {mes_config.strftime('%m/%Y')} salvas ({len(registros)} canal(is)).")
                st.rerun()
            except Exception as e:
                st.error(f"Falha ao salvar: {e}")

    indices_por_canal = calcular_indices_por_canal(pedidos, canais_todos)
    meta_fat_periodo, meta_margem_periodo, meta_incompleta = calcular_meta_periodo(
        data_inicio, data_fim, metas_por_mes, indices_por_canal
    )
    # Faturamento/margem real do periodo SEMPRE de todas as contas/canais
    # (a meta e um numero unico da empresa toda - nao faz sentido comparar
    # com um subconjunto filtrado na sidebar).
    pedidos_periodo_empresa = pedidos[
        (pedidos["data_pedido_dt"].dt.date >= data_inicio) & (pedidos["data_pedido_dt"].dt.date <= data_fim)
    ]
    faturamento_real = pedidos_periodo_empresa["valor_venda_efetivo"].sum()
    margem_real = pedidos_periodo_empresa["margem_contribuicao"].sum()

    itens_com_custo = itens_f[itens_f["custo_ausente"] == False]  # noqa: E712
    receita_com_custo = itens_com_custo["receita"].sum()
    margem_com_custo = itens_com_custo["margem_contribuicao"].sum()
    margem_pct_media = (margem_com_custo / receita_com_custo * 100) if receita_com_custo else 0

    mes_corrente = _hoje_brasilia().replace(day=1)
    projecao_fat_mes, pct_projecao_fat_meta = calcular_projecao_mes(
        pedidos, mes_corrente, metas_por_mes.get(mes_corrente), indices_por_canal,
        campo="valor_venda_efetivo", campo_meta="meta_faturamento",
    )
    projecao_margem_mes, pct_projecao_margem_meta = calcular_projecao_mes(
        pedidos, mes_corrente, metas_por_mes.get(mes_corrente), indices_por_canal,
        campo="margem_contribuicao", campo_meta="meta_margem_valor",
    )

    # Meta do MES INTEIRO (nao a do periodo filtrado ao lado) - mesma base
    # que calcular_projecao_mes usa por dentro pra tirar o % - reconstruida
    # aqui so pra poder mostrar a diferenca em R$, nao so em %.
    metas_mes_corrente = metas_por_mes.get(mes_corrente) or {}
    meta_fat_mes_corrente = sum((m.get("meta_faturamento") or 0.0) for m in metas_mes_corrente.values())
    meta_margem_mes_corrente = sum(
        (m.get("meta_faturamento") or 0.0) * (m.get("meta_margem_pct") or 0.0) / 100
        for m in metas_mes_corrente.values()
    )

    def _sub_diferenca_meta(valor: float | None, meta: float) -> str | None:
        if valor is None or not meta:
            return None
        diferenca = valor - meta
        return f"{_fmt_moeda(abs(diferenca))} {'acima' if diferenca >= 0 else 'abaixo'} da meta"

    sub_projecao_fat = _sub_diferenca_meta(projecao_fat_mes, meta_fat_mes_corrente)
    sub_projecao_margem = _sub_diferenca_meta(projecao_margem_mes, meta_margem_mes_corrente)

    with st.container(border=True):
        st.caption("Faturamento e margem (com meta e projeção) SEMPRE somam todas as contas/canais, independente do filtro ao lado.")

        cm1, cm2, cm3, cm4 = st.columns(4)
        with cm1:
            _kpi_card("💰 Faturamento", _fmt_moeda(faturamento_real), "neutral")
        with cm2:
            pct_fat = (faturamento_real / meta_fat_periodo * 100) if meta_fat_periodo else None
            _kpi_card(
                "🎯 Meta de Faturamento",
                _fmt_moeda(meta_fat_periodo) if not meta_incompleta else "sem meta",
                "neutral",
                sub=(f"{pct_fat - 100:+.1f}% da meta" if pct_fat is not None else None),
            )
        with cm3:
            # Verde so quando bate a meta (nao so "e positivo") - uma margem
            # positiva mas bem abaixo da meta nao e motivo pra comemorar.
            # Sem meta cadastrada, cai pro sinal (positivo/negativo) como
            # unico criterio disponivel.
            status_margem_real = (margem_real >= meta_margem_periodo) if meta_margem_periodo else (margem_real >= 0)
            _kpi_card(
                "📊 Margem", _fmt_moeda(margem_real), "green" if status_margem_real else "red",
                sub=(f"<b>{pct1(margem_real / faturamento_real)}</b> do faturamento" if faturamento_real else None),
            )
        with cm4:
            pct_margem = (margem_real / meta_margem_periodo * 100) if meta_margem_periodo else None
            _kpi_card(
                "🎯 Meta de Margem",
                _fmt_moeda(meta_margem_periodo) if not meta_incompleta else "sem meta",
                "neutral",
                sub="<br>".join(filter(None, [
                    (f"<b>{pct1(meta_margem_periodo / meta_fat_periodo)}</b> do faturamento"
                     if (meta_fat_periodo and meta_margem_periodo and not meta_incompleta) else None),
                    (f"{pct_margem - 100:+.1f}% da meta" if pct_margem is not None else None),
                ])) or None,
            )
        if meta_incompleta:
            st.caption("⚠️ Algum mês do período selecionado ainda não tem meta cadastrada acima.")

        cp1, cp2, cp3, cp4 = st.columns(4)
        status_fat_proj = "green" if (pct_projecao_fat_meta is None and (projecao_fat_mes or 0) >= 0) or (pct_projecao_fat_meta is not None and pct_projecao_fat_meta >= 100) else "red"
        with cp1:
            _kpi_card(
                f"📈 Projeção Faturamento ({mes_corrente.strftime('%m/%Y')})",
                _fmt_moeda(projecao_fat_mes) if projecao_fat_mes is not None else "sem dado suficiente",
                status_fat_proj if projecao_fat_mes is not None else "neutral",
                sub=sub_projecao_fat,
            )
        with cp2:
            _kpi_card(
                "% da Meta (projeção fat.)",
                f"{pct_projecao_fat_meta:.1f}%" if pct_projecao_fat_meta is not None else "sem meta",
                status_fat_proj if pct_projecao_fat_meta is not None else "neutral",
                sub=(f"{pct_projecao_fat_meta - 100:+.1f}pp" if pct_projecao_fat_meta is not None else None),
            )
        status_margem_proj = "green" if (pct_projecao_margem_meta is None and (projecao_margem_mes or 0) >= 0) or (pct_projecao_margem_meta is not None and pct_projecao_margem_meta >= 100) else "red"
        with cp3:
            _kpi_card(
                f"📈 Projeção Margem ({mes_corrente.strftime('%m/%Y')})",
                _fmt_moeda(projecao_margem_mes) if projecao_margem_mes is not None else "sem dado suficiente",
                status_margem_proj if projecao_margem_mes is not None else "neutral",
                sub=sub_projecao_margem,
            )
        with cp4:
            _kpi_card(
                "% da Meta (projeção margem)",
                f"{pct_projecao_margem_meta:.1f}%" if pct_projecao_margem_meta is not None else "sem meta",
                status_margem_proj if pct_projecao_margem_meta is not None else "neutral",
                sub=(f"{pct_projecao_margem_meta - 100:+.1f}pp" if pct_projecao_margem_meta is not None else None),
            )
        st.caption(
            "Projeção sempre do MÊS CORRENTE inteiro (independente do período filtrado ao lado): pega o ritmo real "
            "de venda/margem por dia da semana já observado este mês e extrapola pros dias que faltam. "
            "🟢 verde = na meta (ou positivo, se ainda sem meta cadastrada) · 🔴 vermelho piscando = abaixo da meta (ou negativo)."
        )

        st.divider()

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Pedidos", f"{len(pedidos_f):,}".replace(",", "."))
        c2.metric("Receita total", _fmt_moeda(pedidos_f["receita"].sum()))
        c3.metric("Margem total", _fmt_moeda(pedidos_f["margem_contribuicao"].sum()))
        c4.metric("Margem % (só c/ custo)", f"{margem_pct_media:.1f}%")

        c5, c6 = st.columns(2)
        c5.metric("Pedidos com margem negativa", int((pedidos_f["margem_contribuicao"] < 0).sum()))
        c6.metric("Pedidos com custo ausente", int((pedidos_f["custo_ausente"] == True).sum()))  # noqa: E712

    # -- Vendas abaixo do custo (alerta) -----------------------------------
    abaixo_custo = itens_f[
        (itens_f["custo_ausente"] == False)  # noqa: E712
        & (itens_f["cmv"] > 0)
        & (itens_f["receita"] < itens_f["cmv"])
    ]
    n_abaixo_custo = len(abaixo_custo)

    if n_abaixo_custo > 0:
        st.markdown(
            """
            <style>
            @keyframes piscar_abaixo_custo { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
            .alerta-abaixo-custo {
                animation: piscar_abaixo_custo 1.1s infinite;
                background-color: #d32f2f; color: white; padding: 14px;
                border-radius: 8px; font-weight: bold; text-align: center;
                margin-bottom: 8px;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )
        st.markdown(
            f'<div class="alerta-abaixo-custo">🚨 {n_abaixo_custo} venda(s) abaixo do CUSTO da mercadoria '
            f'no período (nem o CMV a receita cobre) - clique abaixo pra ver quais</div>',
            unsafe_allow_html=True,
        )
        if st.button(f"🔎 Ver os {n_abaixo_custo} caso(s) de venda abaixo do custo"):
            st.session_state["mostrar_abaixo_custo"] = not st.session_state.get("mostrar_abaixo_custo", False)

        if st.session_state.get("mostrar_abaixo_custo"):
            # Referencia de custo "correto" do codigo pai: a moda do custo
            # unitario entre TODOS os irmaos (nao so o periodo filtrado) -
            # se essa venda diverge dessa referencia, o problema e o CUSTO
            # cadastrado (provavel erro de digitacao); se bate com a
            # referencia, o custo esta certo e o problema e o PRECO de venda.
            itens_ref = itens.copy()
            itens_ref["codigo_pai"] = itens_ref["sku"].map(_codigo_pai)
            itens_ref["custo_unitario"] = itens_ref["cmv"] / itens_ref["quantidade"].replace(0, pd.NA)
            custo_referencia = itens_ref.groupby("codigo_pai")["custo_unitario"].agg(
                lambda s: s.mode().iloc[0] if not s.mode().empty else s.median()
            )

            detalhe = abaixo_custo.copy()
            detalhe["codigo_pai"] = detalhe["sku"].map(_codigo_pai)
            detalhe["custo_unitario"] = detalhe["cmv"] / detalhe["quantidade"].replace(0, pd.NA)
            detalhe["custo_referencia"] = detalhe["codigo_pai"].map(custo_referencia)
            detalhe["perda"] = detalhe["cmv"] - detalhe["receita"]
            if "anuncio_id" not in detalhe.columns:
                detalhe["anuncio_id"] = None
            if "numero_ecommerce" not in detalhe.columns:
                detalhe["numero_ecommerce"] = None

            def _sugestao(row) -> str:
                if pd.notna(row["custo_referencia"]) and abs(row["custo_unitario"] - row["custo_referencia"]) > 0.01:
                    return (
                        f"⚠️ Revisar CUSTO cadastrado - diverge dos irmãos "
                        f"(R$ {row['custo_unitario']:.2f} vs R$ {row['custo_referencia']:.2f} do grupo)"
                    )
                return "💲 Revisar PREÇO de venda ou pausar anúncio - custo cadastrado bate com os irmãos"

            detalhe["sugestão"] = detalhe.apply(_sugestao, axis=1)

            # data_editor (mesmo com tudo desabilitado) deixa selecionar e
            # copiar o texto de UMA celula so - st.dataframe normal so deixa
            # selecionar a linha inteira, dificultava copiar so o codigo do
            # anuncio ou o numero da venda no marketplace.
            st.data_editor(
                detalhe[
                    [
                        "numero_pedido", "numero_ecommerce", "canal", "codigo_pai", "sku", "anuncio_id",
                        "quantidade", "receita", "cmv", "perda", "sugestão",
                    ]
                ].sort_values("perda", ascending=False),
                hide_index=True,
                use_container_width=True,
                disabled=True,
                key="editor_abaixo_custo",
                column_config={
                    "numero_pedido": "Pedido (Tiny)",
                    "numero_ecommerce": "Nº da venda (marketplace)",
                    "canal": "Marketplace/conta",
                    "codigo_pai": "Código pai",
                    "anuncio_id": "Anúncio (ML)",
                    "receita": st.column_config.NumberColumn("Receita", format="R$ %.2f"),
                    "cmv": st.column_config.NumberColumn("CMV", format="R$ %.2f"),
                    "perda": st.column_config.NumberColumn("Perda (CMV − receita)", format="R$ %.2f"),
                },
            )
            st.caption(
                "Clique numa célula (ex.: Anúncio ou Nº da venda) e Ctrl+C pra copiar só aquele valor. "
                "'Nº da venda (marketplace)' e 'Anúncio (ML)' só aparecem pra vendas processadas depois "
                "desses recursos existirem - em branco = ainda não capturado (não tem como o dashboard "
                "buscar isso ao vivo)."
            )
    else:
        st.success("✅ Nenhuma venda abaixo do custo da mercadoria no período.")

    # -- Alertas de estoque/Ads (grade furada, estoque zerado) -------------
    try:
        url_alertas = _config("SUPABASE_URL").rstrip("/")
        key_alertas = _config("SUPABASE_ANON_KEY")
        resp_alertas = requests.get(
            f"{url_alertas}/rest/v1/margin_monitor_alertas_estoque",
            headers={"apikey": key_alertas, "Authorization": f"Bearer {key_alertas}"},
            params={"select": "*", "ativo": "eq.true", "order": "criado_em.desc"},
            timeout=15,
        )
        resp_alertas.raise_for_status()
        alertas_estoque = pd.DataFrame(resp_alertas.json())
        if not alertas_estoque.empty:
            alertas_estoque = alertas_estoque[
                alertas_estoque["conta_tiny"].isin(contas_selecionadas)
                & alertas_estoque["canal"].isin(canais_selecionados)
            ]
    except Exception:
        alertas_estoque = pd.DataFrame()

    if not alertas_estoque.empty:
        st.markdown(
            """
            <style>
            @keyframes piscar_alerta_estoque { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
            .alerta-estoque {
                animation: piscar_alerta_estoque 1.1s infinite;
                background-color: #b8860b; color: white; padding: 14px;
                border-radius: 8px; font-weight: bold; text-align: center;
                margin-bottom: 8px;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )
        n_grade = int((alertas_estoque["tipo"] == "grade_furada").sum())
        n_zerado = int((alertas_estoque["tipo"] == "estoque_zerado").sum())
        st.markdown(
            f'<div class="alerta-estoque">📦 {n_grade} grade(s) furada(s) com ADS ativo · '
            f"{n_zerado} produto(s) com estoque zerado - clique abaixo pra ver quais</div>",
            unsafe_allow_html=True,
        )
        if st.button(f"🔎 Ver os {len(alertas_estoque)} alerta(s) de estoque/Ads"):
            st.session_state["mostrar_alertas_estoque"] = not st.session_state.get("mostrar_alertas_estoque", False)
        if st.session_state.get("mostrar_alertas_estoque"):
            st.dataframe(
                alertas_estoque[["canal", "anuncio_id", "tipo", "detalhe", "criado_em"]],
                hide_index=True,
                use_container_width=True,
                column_config={
                    "canal": "Canal",
                    "anuncio_id": "Anúncio (ML)",
                    "tipo": "Tipo",
                    "detalhe": "Detalhe",
                    "criado_em": "Detectado em",
                },
            )
            st.caption(
                "Grade furada = menos da metade dos tamanhos daquela cor sem estoque, com ADS (Product Ads) "
                "ativo no anúncio. Estoque zerado = produto sem variação com estoque em 0 - recomendado "
                "pausar o anúncio. Por enquanto só alerta, não pausa nada sozinho."
            )

    _renderizar_saude_compacta()
    _renderizar_controle_minibike(itens)

    st.subheader("Faturamento e margem por marketplace")
    pedidos_f_mkt = pedidos_f.copy()
    pedidos_f_mkt["marketplace"] = pedidos_f_mkt["canal"].map(_marketplace_generico)
    por_mkt = (
        pedidos_f_mkt.groupby("marketplace")
        .agg(receita=("receita", "sum"), margem=("margem_contribuicao", "sum"), pedidos=("numero_pedido", "count"))
        .reset_index()
    )
    por_mkt["margem_pct"] = (por_mkt["margem"] / por_mkt["receita"] * 100).round(1)
    por_mkt = por_mkt.sort_values("margem", ascending=False)
    por_mkt["margem_abs"] = por_mkt["margem"].abs()
    escala_mkt = _cores_para_categorias(por_mkt["marketplace"].tolist())

    pc1, pc2 = st.columns(2)
    with pc1:
        st.markdown("##### 💰 Faturamento por Marketplace")
        st.altair_chart(
            _grafico_pizza(por_mkt, "marketplace", "receita", "Marketplace", cores=escala_mkt),
            use_container_width=True,
        )
    with pc2:
        st.markdown("##### 📊 Margem por Marketplace")
        st.altair_chart(
            _grafico_pizza(por_mkt, "marketplace", "margem_abs", "Marketplace", cores=escala_mkt),
            use_container_width=True,
        )
        st.caption(
            "Tamanho da fatia = valor absoluto (margem negativa também vira fatia) - passe o mouse ou "
            "veja a tabela abaixo pro sinal real."
        )

    pc1b, pc2b = st.columns(2)
    with pc1b:
        st.markdown("##### 🧾 Pedidos por Marketplace")
        st.altair_chart(
            _grafico_pizza(por_mkt, "marketplace", "pedidos", "Marketplace", cores=escala_mkt, eh_moeda=False),
            use_container_width=True,
        )
    with pc2b:
        st.markdown("##### 📈 Margem % por Marketplace")
        st.altair_chart(
            _grafico_barra_margem_pct(por_mkt, "marketplace", "margem_pct", "Marketplace"),
            use_container_width=True,
        )
        st.caption(
            "Margem % = margem ÷ receita de CADA marketplace (não é fatia de pizza - é a taxa própria "
            "dele, por isso barra em vez de pizza). Diferente do \"% do total\" na pizza de margem acima, "
            "que é a participação daquele marketplace dentro da margem somada de todos."
        )

    st.markdown("###### Detalhado por conta")
    pedidos_f_mkt["conta"] = pedidos_f_mkt["canal"].map(_nome_conta)
    por_conta = (
        pedidos_f_mkt.groupby(["marketplace", "conta"])
        .agg(receita=("receita", "sum"), margem=("margem_contribuicao", "sum"), pedidos=("numero_pedido", "count"))
        .reset_index()
    )
    por_conta["margem_pct"] = (por_conta["margem"] / por_conta["receita"] * 100).round(1)
    total_receita_conta = por_conta["receita"].sum()
    total_margem_conta = por_conta["margem"].abs().sum()
    por_conta["pct_receita"] = (por_conta["receita"] / total_receita_conta * 100).round(1) if total_receita_conta else 0.0
    por_conta["pct_margem"] = (por_conta["margem"].abs() / total_margem_conta * 100).round(1) if total_margem_conta else 0.0
    por_conta = por_conta.sort_values(["marketplace", "margem"], ascending=[True, False])
    st.dataframe(
        por_conta[["marketplace", "conta", "receita", "pct_receita", "margem", "pct_margem", "margem_pct", "pedidos"]],
        hide_index=True,
        use_container_width=True,
        column_config={
            "marketplace": "Marketplace",
            "conta": "Conta",
            "receita": st.column_config.NumberColumn("Receita", format="R$ %.2f"),
            "pct_receita": st.column_config.NumberColumn("% do Faturamento", format="%.1f%%"),
            "margem": st.column_config.NumberColumn("Margem", format="R$ %.2f"),
            "pct_margem": st.column_config.NumberColumn("% da Margem", format="%.1f%%"),
            "margem_pct": st.column_config.NumberColumn("Margem %", format="%.1f%%"),
            "pedidos": "Pedidos",
        },
    )

    st.subheader("Faturamento e margem por categoria de produto")
    try:
        categorias_produto = carregar_categorias_produto()
    except Exception:
        categorias_produto = {}
        st.caption(
            "⚪ Categoria ainda não disponível - falta rodar supabase_schema_categorias.sql no Supabase."
        )

    itens_f_cat = itens_f.copy()
    itens_f_cat["codigo_pai"] = itens_f_cat["sku"].map(_codigo_pai)
    itens_f_cat["categoria"] = itens_f_cat["codigo_pai"].map(categorias_produto).fillna(SEM_CATEGORIA)
    por_categoria = (
        itens_f_cat.groupby("categoria")
        .agg(receita=("receita", "sum"), margem=("margem_contribuicao", "sum"), pedidos=("numero_pedido", "nunique"))
        .reset_index()
    )
    por_categoria["margem_pct"] = (por_categoria["margem"] / por_categoria["receita"] * 100).round(1)
    por_categoria = por_categoria.sort_values("margem", ascending=False)
    por_categoria["margem_abs"] = por_categoria["margem"].abs()
    total_receita_cat = por_categoria["receita"].sum()
    total_margem_cat = por_categoria["margem_abs"].sum()
    por_categoria["pct_receita"] = (por_categoria["receita"] / total_receita_cat * 100).round(1) if total_receita_cat else 0.0
    por_categoria["pct_margem"] = (por_categoria["margem_abs"] / total_margem_cat * 100).round(1) if total_margem_cat else 0.0
    escala_cat = _cores_para_categorias(por_categoria["categoria"].tolist())

    pc3, pc4 = st.columns(2)
    with pc3:
        st.markdown("##### 💰 Faturamento por Categoria")
        st.altair_chart(
            _grafico_pizza(por_categoria, "categoria", "receita", "Categoria", cores=escala_cat),
            use_container_width=True,
        )
    with pc4:
        st.markdown("##### 📊 Margem por Categoria")
        st.altair_chart(
            _grafico_pizza(por_categoria, "categoria", "margem_abs", "Categoria", cores=escala_cat),
            use_container_width=True,
        )
        st.caption(
            "Tamanho da fatia = valor absoluto (margem negativa também vira fatia) - passe o mouse ou "
            "veja a tabela abaixo pro sinal real."
        )

    pc5, pc6 = st.columns(2)
    with pc5:
        st.markdown("##### 🧾 Pedidos por Categoria")
        st.altair_chart(
            _grafico_pizza(por_categoria, "categoria", "pedidos", "Categoria", cores=escala_cat, eh_moeda=False),
            use_container_width=True,
        )
    with pc6:
        st.markdown("##### 📈 Margem % por Categoria")
        st.altair_chart(
            _grafico_barra_margem_pct(por_categoria, "categoria", "margem_pct", "Categoria"),
            use_container_width=True,
        )
        st.caption(
            "Margem % = margem ÷ receita de CADA categoria (não é fatia de pizza - é a taxa própria "
            "dela, por isso barra em vez de pizza). Diferente do \"% do total\" na pizza de margem acima, "
            "que é a participação daquela categoria dentro da margem somada de todas."
        )
    st.caption(
        f'"{SEM_CATEGORIA}" = produto que ainda não vendeu pelo Mercado Livre (única fonte da categoria, '
        "via API) ou que ainda não foi classificado nesse ciclo."
    )
    st.dataframe(
        por_categoria[["categoria", "receita", "pct_receita", "margem", "pct_margem", "margem_pct", "pedidos"]],
        hide_index=True,
        use_container_width=True,
        column_config={
            "categoria": "Categoria",
            "receita": st.column_config.NumberColumn("Receita", format="R$ %.2f"),
            "pct_receita": st.column_config.NumberColumn("% do Faturamento", format="%.1f%%"),
            "margem": st.column_config.NumberColumn("Margem", format="R$ %.2f"),
            "pct_margem": st.column_config.NumberColumn("% da Margem", format="%.1f%%"),
            "margem_pct": st.column_config.NumberColumn("Margem %", format="%.1f%%"),
            "pedidos": "Pedidos",
        },
    )

# ---- Metas diárias --------------------------------------------------------
with aba_metas:
    st.caption(
        "Recria a planilha de metas diária automaticamente a partir do Supabase - Realizado, Pedidos, "
        "Tkmedio, Gap, Projeção e Acumulados não precisam mais ser preenchidos à mão todo dia. "
        "Só a Meta e a Hiper Meta de cada canal são cadastradas (aba Visão geral), 1 vez por mês."
    )
    mes_relatorio = st.date_input(
        "Mês do relatório", value=_hoje_brasilia().replace(day=1), format="DD/MM/YYYY", key="mes_relatorio_diario"
    ).replace(day=1)

    metas_mes_relatorio = metas_por_mes.get(mes_relatorio, {})
    if not metas_mes_relatorio:
        st.warning(
            f"Nenhuma meta cadastrada pra {mes_relatorio.strftime('%m/%Y')} ainda - cadastre na aba "
            "'Visão geral' (expander 'Meta do mês'). O relatório abaixo funciona mesmo sem meta "
            "(fica só com Realizado/Pedidos/Tkmedio), mas Meta/Gap/Projeção ficam zerados."
        )

    relatorio = montar_relatorio_diario(pedidos, mes_relatorio, metas_mes_relatorio, indices_por_canal, canais_todos)

    st.dataframe(
        relatorio,
        hide_index=True,
        use_container_width=True,
        height=600,
        column_config={
            "dia": st.column_config.NumberColumn("//"),
            "data": "Data",
            "dia_semana": "Dia/Semana",
            "canal": "Marketplace",
            "meta": st.column_config.NumberColumn("Meta", format="R$ %.2f"),
            "hiper_meta": st.column_config.NumberColumn("Hiper Meta", format="R$ %.2f"),
            "realizado": st.column_config.NumberColumn("Realizado", format="R$ %.2f"),
            "gap": st.column_config.NumberColumn("Gap", format="R$ %.2f"),
            "pedidos": st.column_config.NumberColumn("Pedidos"),
            "tkmedio": st.column_config.NumberColumn("Tkmédio", format="R$ %.2f"),
            "projeção": st.column_config.NumberColumn("Projeção", format="R$ %.2f"),
            "gap_acumulado": st.column_config.NumberColumn("Gap Acumulado", format="R$ %.2f"),
            "acumulado_meta": st.column_config.NumberColumn("Acumulado Meta", format="R$ %.2f"),
            "acumulado_hiper_meta": st.column_config.NumberColumn("Acumulado Hiper Meta", format="R$ %.2f"),
            "acumulado_realizado": st.column_config.NumberColumn("Acumulado Realizado", format="R$ %.2f"),
        },
    )

    buffer_relatorio = io.BytesIO()
    relatorio.to_excel(buffer_relatorio, index=False, sheet_name=mes_relatorio.strftime("%B %Y"))
    st.download_button(
        "⬇️ Baixar relatório (Excel)",
        buffer_relatorio.getvalue(),
        f"metas_{mes_relatorio.strftime('%Y_%m')}.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

# ---- Produtos -----------------------------------------------------------
with aba_produtos:
    if itens_f.empty:
        st.info("Sem dados de item no período selecionado.")
    else:
        por_sku = (
            itens_f.groupby("sku")
            .agg(
                receita=("receita", "sum"),
                margem=("margem_contribuicao", "sum"),
                quantidade=("quantidade", "sum"),
                pedidos=("numero_pedido", "nunique"),
            )
            .reset_index()
        )
        por_sku["margem_pct"] = (por_sku["margem"] / por_sku["receita"] * 100).round(1)
        por_sku["codigo_pai"] = por_sku["sku"].map(_codigo_pai)
        por_sku["categoria"] = por_sku["codigo_pai"].map(categorias_produto).fillna(SEM_CATEGORIA)

        categorias_existentes = sorted(set(c for c in categorias_produto.values() if c))
        categorias_filtro = st.multiselect(
            "Filtrar por categoria", options=sorted(set(por_sku["categoria"])), key="filtro_categoria_produtos"
        )
        if categorias_filtro:
            por_sku = por_sku[por_sku["categoria"].isin(categorias_filtro)]

        colunas_exibir_sku = ["sku", "codigo_pai", "categoria", "receita", "margem", "margem_pct", "quantidade", "pedidos"]
        tab_piores, tab_melhores, tab_todos = st.tabs(["Piores margens", "Melhores margens", "Todos os SKUs"])
        with tab_piores:
            st.dataframe(
                por_sku.sort_values("margem").head(30)[colunas_exibir_sku], hide_index=True, use_container_width=True
            )
        with tab_melhores:
            st.dataframe(
                por_sku.sort_values("margem", ascending=False).head(30)[colunas_exibir_sku],
                hide_index=True,
                use_container_width=True,
            )
        with tab_todos:
            st.dataframe(por_sku.sort_values("margem")[colunas_exibir_sku], hide_index=True, use_container_width=True)

        with st.expander("🏷️ Classificar categoria manualmente"):
            st.caption(
                "Escolha uma categoria já existente no catálogo pra cada código pai. Vale pra produto "
                "que ainda não vendeu pelo Mercado Livre (única fonte automática de categoria) - grava "
                "na hora, sem esperar o próximo ciclo."
            )
            por_codigo_pai = (
                por_sku.groupby(["codigo_pai", "categoria"])
                .agg(receita=("receita", "sum"), pedidos=("pedidos", "sum"))
                .reset_index()
                .sort_values("receita", ascending=False)
            )
            por_codigo_pai["categoria_nova"] = por_codigo_pai["categoria"]
            editado_categoria = st.data_editor(
                por_codigo_pai[["codigo_pai", "categoria", "receita", "pedidos", "categoria_nova"]],
                column_config={
                    "codigo_pai": st.column_config.TextColumn("Código pai"),
                    "categoria": st.column_config.TextColumn("Categoria atual"),
                    "receita": st.column_config.NumberColumn("Receita", format="R$ %.2f"),
                    "categoria_nova": st.column_config.SelectboxColumn(
                        "Nova categoria", options=categorias_existentes
                    ),
                },
                disabled=["codigo_pai", "categoria", "receita", "pedidos"],
                hide_index=True,
                use_container_width=True,
                key="editor_categorias",
            )
            if st.button("💾 Salvar categorias escolhidas"):
                alterados = editado_categoria[
                    editado_categoria["categoria_nova"].notna()
                    & (editado_categoria["categoria_nova"] != editado_categoria["categoria"])
                ]
                if alterados.empty:
                    st.warning("Nenhuma categoria nova escolhida pra salvar.")
                else:
                    registros = (
                        alterados[["codigo_pai", "categoria_nova"]]
                        .rename(columns={"categoria_nova": "categoria"})
                        .to_dict("records")
                    )
                    try:
                        salvar_categorias_no_supabase(registros)
                        st.success(f"{len(registros)} categoria(s) salva(s).")
                        carregar_categorias_produto.clear()
                        st.rerun()
                    except Exception as e:
                        st.error(f"Falha ao salvar: {e}")

# ---- Custos pendentes ----------------------------------------------------
with aba_custos:
    sem_custo = itens_f[itens_f["custo_ausente"] == True]  # noqa: E712

    if sem_custo.empty:
        st.success("Nenhum produto sem custo no filtro atual.")
    else:
        resumo_sem_custo = (
            sem_custo.groupby("sku")
            .agg(
                quantidade=("quantidade", "sum"), receita_afetada=("receita", "sum"), pedidos=("numero_pedido", "nunique")
            )
            .reset_index()
            .sort_values("receita_afetada", ascending=False)
        )
        st.write(
            f"**{len(resumo_sem_custo)} SKU(s)** sem custo, afetando "
            f"**{_fmt_moeda(resumo_sem_custo['receita_afetada'].sum())}** de receita no período."
        )

        buffer_xlsx = io.BytesIO()
        resumo_sem_custo.assign(custo=None).to_excel(buffer_xlsx, index=False, sheet_name="custos_pendentes")
        st.download_button(
            "⬇️ Baixar lista (Excel) para preencher e importar",
            buffer_xlsx.getvalue(),
            "produtos_sem_custo.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

        st.caption(
            "Preenche a coluna 'custo' e importa de volta abaixo, ou edita direto na tabela mais "
            "embaixo. Preencher o custo de UM tamanho aplica automaticamente o mesmo custo a "
            "todos os tamanhos do mesmo código pai (custo não muda por tamanho). Nos dois casos "
            "grava no Supabase na hora. Pedidos NOVOS já usam o custo certo no ciclo seguinte; "
            "pedidos JÁ LANÇADOS com esse SKU (que aparecem como 'custo ausente' hoje) são "
            "corrigidos automaticamente pelo monitor.py em até ~15 min (ele não pode escrever "
            "aqui direto - só o dashboard - por segurança, já que esse link é compartilhado com "
            "o time)."
        )

        arquivo = st.file_uploader("Importar planilha preenchida", type=["xlsx", "csv"], key="upload_custos")
        if arquivo is not None:
            tabela_importada = (
                pd.read_excel(arquivo) if arquivo.name.endswith(".xlsx") else pd.read_csv(arquivo)
            )
            faltando = {"sku", "custo"} - set(tabela_importada.columns)
            if faltando:
                st.error(f"Planilha sem a(s) coluna(s): {', '.join(faltando)}")
            else:
                validos = tabela_importada[
                    tabela_importada["custo"].notna() & (pd.to_numeric(tabela_importada["custo"], errors="coerce") > 0)
                ]
                if validos.empty:
                    st.warning("Nenhuma linha com custo preenchido nessa planilha.")
                elif st.button(f"💾 Importar {len(validos)} custo(s)"):
                    registros = validos[["sku", "custo"]].astype({"sku": str}).to_dict("records")
                    try:
                        registros = expandir_por_codigo_pai(registros)
                        salvar_custos_no_supabase(registros)
                        st.success(f"{len(registros)} custo(s) salvo(s) no Supabase (incluindo tamanhos irmãos).")
                        carregar_tabela.clear()
                        st.rerun()
                    except Exception as e:
                        st.error(f"Falha ao salvar: {e}")

        resumo_sem_custo["codigo_pai"] = resumo_sem_custo["sku"].map(_codigo_pai)
        resumo_sem_custo["custo_novo"] = None
        editado = st.data_editor(
            resumo_sem_custo[["sku", "codigo_pai", "quantidade", "receita_afetada", "pedidos", "custo_novo"]],
            column_config={
                "codigo_pai": st.column_config.TextColumn("Código pai"),
                "custo_novo": st.column_config.NumberColumn("Custo (R$)", min_value=0.0, step=0.01),
            },
            disabled=["sku", "codigo_pai", "quantidade", "receita_afetada", "pedidos"],
            hide_index=True,
            use_container_width=True,
            key="editor_custos",
        )

        if st.button("💾 Salvar custos preenchidos"):
            preenchidos = editado[editado["custo_novo"].notna() & (editado["custo_novo"] > 0)]
            if preenchidos.empty:
                st.warning("Nenhum custo preenchido pra salvar.")
            else:
                registros = preenchidos[["sku", "custo_novo"]].rename(columns={"custo_novo": "custo"}).to_dict("records")
                try:
                    registros = expandir_por_codigo_pai(registros)
                    salvar_custos_no_supabase(registros)
                    st.success(f"{len(registros)} custo(s) salvo(s) no Supabase (incluindo tamanhos irmãos).")
                    carregar_tabela.clear()
                    st.rerun()
                except Exception as e:
                    st.error(f"Falha ao salvar: {e}")

# ---- Venda a venda --------------------------------------------------------
with aba_vendas:
    coluna_ordenacao = "processado_em" if "processado_em" in pedidos_f.columns else "numero_pedido"
    tabela_vendas = pedidos_f.sort_values(coluna_ordenacao, ascending=False).copy()

    # Pedidos gravados antes do detalhamento (ou ainda nao recalculados pelo
    # monitor) nao tem valor_venda/cmv/imposto/comissao/frete/ads - cai pra
    # receita/None em vez de sumir da tabela.
    for coluna in ["cmv", "imposto", "comissao", "frete", "ads"]:
        if coluna not in tabela_vendas.columns:
            tabela_vendas[coluna] = None
    if "valor_venda" not in tabela_vendas.columns:
        tabela_vendas["valor_venda"] = None
    tabela_vendas["valor_venda"] = tabela_vendas["valor_venda"].fillna(tabela_vendas["receita"])

    # numero_ecommerce (nº da venda no marketplace) so existe em
    # margin_monitor_itens, nao em margin_monitor_pedidos - traz pra ca via
    # merge (1 pedido pode ter varios itens, mas todos com o mesmo
    # numero_ecommerce, por isso o drop_duplicates).
    if "numero_ecommerce" in itens.columns:
        mapa_ecommerce = itens[["conta_tiny", "numero_pedido", "numero_ecommerce"]].drop_duplicates(
            subset=["conta_tiny", "numero_pedido"]
        )
        tabela_vendas = tabela_vendas.merge(mapa_ecommerce, on=["conta_tiny", "numero_pedido"], how="left")
    else:
        tabela_vendas["numero_ecommerce"] = None
    tabela_vendas["numero_ecommerce"] = tabela_vendas["numero_ecommerce"].fillna("")

    # processado_em = hora em que ESTE pedido foi gravado pela 1a vez no
    # Supabase (default now() na coluna, nao muda em upsert - ver
    # supabase_schema.sql) - e o jeito de validar "isso realmente acabou de
    # sincronizar" direto na tabela, ja que data_pedido do Tiny so tem DIA,
    # sem horario.
    if "processado_em" in tabela_vendas.columns:
        tabela_vendas["sincronizado_em"] = (
            pd.to_datetime(tabela_vendas["processado_em"], utc=True, errors="coerce") - pd.Timedelta(hours=3)
        ).dt.strftime("%d/%m %H:%M")
    else:
        tabela_vendas["sincronizado_em"] = None

    st.caption(
        "Valor Venda → (-) CMV → (-) Imposto → (-) Comissão → (-) Frete → (-) Ads → (=) Margem. "
        "Pro Mercado Livre, Comissão/Frete são o valor REAL cobrado (via API do ML), não estimativa - "
        "os outros canais usam % estimado (Tiny não expõe o valor exato cobrado pelo marketplace). "
        "Vazio = pedido lançado antes desse detalhamento existir. \"Sincronizado em\" é quando ESTE "
        "sistema gravou o pedido (horário de Brasília) - o Tiny não expõe a hora da venda, só a data."
    )

    colunas_exibir = [
        "numero_pedido", "numero_ecommerce", "conta_tiny", "canal", "data_pedido", "sincronizado_em",
        "valor_venda", "cmv", "imposto", "comissao", "frete", "ads", "margem_contribuicao", "margem_pct",
        "custo_ausente", "alertado",
    ]
    st.dataframe(
        tabela_vendas[colunas_exibir],
        hide_index=True,
        use_container_width=True,
        column_config={
            "numero_pedido": "Pedido (Tiny)",
            "numero_ecommerce": "Nº da venda (marketplace)",
            "sincronizado_em": "Sincronizado em",
            "valor_venda": st.column_config.NumberColumn("Valor Venda", format="R$ %.2f"),
            "cmv": st.column_config.NumberColumn("CMV", format="R$ %.2f"),
            "imposto": st.column_config.NumberColumn("Imposto", format="R$ %.2f"),
            "comissao": st.column_config.NumberColumn("Comissão", format="R$ %.2f"),
            "frete": st.column_config.NumberColumn("Frete", format="R$ %.2f"),
            "ads": st.column_config.NumberColumn("Ads", format="R$ %.2f"),
            "margem_contribuicao": st.column_config.NumberColumn("Margem", format="R$ %.2f"),
            "margem_pct": st.column_config.NumberColumn("Margem %", format="%.1f%%"),
        },
    )

# ---- Ads Mercado Livre / Shopee -----------------------------------------
try:
    ads_campanhas = carregar_ads_campanhas()
except Exception:
    ads_campanhas = pd.DataFrame()

with aba_ads_ml:
    st.subheader("📢 Monitor de Ads — Mercado Livre")
    if ads_campanhas.empty:
        st.info("Sem dados ainda - o job diário (ads_monitor_job.py) ainda não rodou.")
    else:
        _renderizar_aba_ads(ads_campanhas, "mercado_livre")

with aba_ads_shopee:
    st.subheader("📢 Monitor de Ads — Shopee")
    if ads_campanhas.empty:
        st.info("Sem dados ainda - o job diário (ads_monitor_job.py) ainda não rodou.")
    else:
        _renderizar_aba_ads(ads_campanhas, "shopee")

with aba_saude:
    st.subheader("🩺 Saúde das contas")
    try:
        _renderizar_aba_saude(carregar_saude_contas())
    except Exception as e:
        st.warning(
            f"Não foi possível ler a saúde das contas: {e}. Se a tabela ainda não existe, rode "
            "`supabase_schema_saude_contas.sql` no SQL Editor do Supabase."
        )

with aba_pausados:
    st.subheader("⏸️ Anúncios pausados por marketplace")
    try:
        anuncios_pausados = carregar_anuncios_pausados()
    except Exception as e:
        st.warning(f"Não foi possível ler os anúncios pausados: {e}")
        anuncios_pausados = pd.DataFrame()
    _renderizar_aba_pausados(anuncios_pausados)

with aba_precos:
    _renderizar_calculadora_precos()
