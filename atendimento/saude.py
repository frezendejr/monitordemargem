"""Saude da conta de cada loja nos marketplaces.

- Mercado Livre: a REPUTACAO (cor) e as taxas que a definem (reclamacoes, cancelamentos, atrasos no envio). Tem de ficar VERDE.
- Shopee: a manutencao do VENDEDOR INDICADO. A API da Shopee nao entrega o status do programa, entao acompanhamos os
  indicadores que ele cobra (os que a API fornece) e, ao lado, o desempenho geral da loja com as metas da propria Shopee.
O robo coleta de tempos em tempos, grava um retrato por conta e avisa no WhatsApp quando uma conta PIORA.
Situacoes: ok (tudo certo) < atencao (perto de perder) < falhou (perdeu / fora da meta).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

OK, ATENCAO, FALHOU, SEM_DADOS = "ok", "atencao", "falhou", "sem_dados"
GRAVIDADE = {SEM_DADOS: -1, OK: 0, ATENCAO: 1, FALHOU: 2}
ROTULO = {OK: "Tudo certo", ATENCAO: "Atenção", FALHOU: "Em risco", SEM_DADOS: "Sem dados"}
MERCADO_LIVRE, SHOPEE = "mercado_livre", "shopee"

# --- Mercado Livre (limites do painel de Reputacao do ML para manter a cor verde)
ML_LIMITES = {  # chave da API: (nome, limite como fracao das vendas)
    "claims": ("Reclamações", 0.02),
    "cancellations": ("Canceladas por você", 0.015),
    "delayed_handling_time": ("Envios com atraso", 0.10),
}
ML_ATENCAO_A_PARTIR_DE = 0.40  # a partir de 40% do limite o proprio ML avisa "proximo do limite"
ML_NIVEIS = {
    "5_green": ("Verde", OK), "4_light_green": ("Verde claro", ATENCAO), "3_yellow": ("Amarela", FALHOU),
    "2_orange": ("Laranja", FALHOU), "1_red": ("Vermelha", FALHOU),
}

# --- Shopee: criterios do Vendedor Indicado que a API consegue medir (chave da API: nome, comparador, meta, unidade)
INDICADO = {
    "counterfeit_ip_infringement": ("Anúncios falsificados excluídos", "<=", 1.0, ""),
    "response_rate": ("Taxa de resposta do chat", ">=", 50.0, "%"),
    "shop_rating": ("Avaliação da loja", ">=", 4.20, ""),
}
# --- Shopee: desempenho geral (a meta vem da propria API)
DESEMPENHO = {
    "late_shipment_rate": ("Envios atrasados", "%"),
    "non_fulfillment_rate": ("Pedidos não cumpridos", "%"),
    "cancellation_rate": ("Cancelamentos", "%"),
    "return_refund_rate": ("Devolução e reembolso", "%"),
    "response_rate": ("Taxa de resposta do chat", "%"),
    "shop_rating": ("Avaliação da loja", ""),
    "severe_listing_violations": ("Violações graves de anúncio", ""),
    "other_listing_violations": ("Outras violações de anúncio", ""),
    "prohibited_listings": ("Anúncios proibidos", ""),
    "counterfeit_ip_infringement": ("Anúncios falsificados ou de propriedade intelectual", ""),
    "spam_listings": ("Anúncios spam", ""),
}
NOTA_GERAL_SHOPEE = {1: "Ruim", 2: "Precisa melhorar", 3: "Bom", 4: "Excelente"}
MARGEM_PERTO_DA_META = 0.10  # dentro de 10% da meta = atencao
_MARGEM_NOTA = 0.10  # a nota da loja vai de 1 a 5: a folga e 0,1 ponto, nao 10%


def _num(valor, casas: int = 2) -> str:
    texto = f"{valor:.{casas}f}".rstrip("0").rstrip(".") if casas else f"{valor:.0f}"
    return texto.replace(".", ",")


def nome_da_conta(marketplace: str, conta: str) -> str:
    numero = str(conta).rsplit("_", 1)[-1]
    return f"Mercado Livre · conta {numero}" if marketplace == MERCADO_LIVRE else f"Shopee · loja {numero}"


def _pior(situacoes) -> str:
    validas = [s for s in situacoes if s != SEM_DADOS]
    return max(validas, key=GRAVIDADE.__getitem__) if validas else SEM_DADOS


def _situacao_contra_meta(valor: float, comparador: str, meta: float, margem_abs: float | None = None) -> str:
    """ok / atencao (perto de perder a meta: 10% dela, ou `margem_abs` quando informada) / falhou."""
    if comparador in ("<", "<="):
        if valor > meta or (comparador == "<" and valor >= meta):
            return FALHOU
        if meta == 0:
            return OK
        folga = margem_abs if margem_abs is not None else meta * MARGEM_PERTO_DA_META
        return ATENCAO if valor >= meta - folga and valor != 0 else OK
    if valor < meta or (comparador == ">" and valor <= meta):
        return FALHOU
    folga = margem_abs if margem_abs is not None else meta * MARGEM_PERTO_DA_META
    return ATENCAO if valor < meta + folga else OK


def _texto_meta(comparador: str, meta: float, unidade: str) -> str:
    sinal = {"<": "menos de", "<=": "no máximo", ">": "mais de", ">=": "pelo menos"}.get(comparador, comparador)
    return f"{sinal} {_num(meta)}{unidade}"


# ------------------------------------------------------------------ Mercado Livre
def avaliar_ml(conta: str, usuario: dict) -> dict:
    """`usuario` = resposta de GET /users/{id} do ML (campo seller_reputation)."""
    rep = (usuario or {}).get("seller_reputation") or {}
    cor, situacao_cor = ML_NIVEIS.get(rep.get("level_id") or "", ("Sem reputação ainda", SEM_DADOS))
    metricas_api = rep.get("metrics") or {}
    vendas = int(((metricas_api.get("sales") or {}).get("completed")) or 0)
    metricas = []
    for chave, (nome, limite) in ML_LIMITES.items():
        m = metricas_api.get(chave)
        if not isinstance(m, dict) or m.get("rate") is None:
            continue
        taxa = float(m["rate"])
        uso = taxa / limite
        situacao = FALHOU if uso >= 1 else ATENCAO if uso >= ML_ATENCAO_A_PARTIR_DE else OK
        metricas.append({
            "grupo": "Reputação", "chave": chave, "nome": nome, "valor": round(taxa * 100, 2),
            "texto_valor": f"{_num(taxa * 100)}%" + (f" ({int(m.get('value') or 0)} de {vendas} vendas)" if vendas else ""),
            "meta_texto": f"até {_num(limite * 100)}%", "situacao": situacao,
        })
    nivel = _pior([situacao_cor] + [m["situacao"] for m in metricas])
    if situacao_cor == SEM_DADOS and metricas:
        nivel = _pior([m["situacao"] for m in metricas])
    perto = [m for m in metricas if m["situacao"] != OK]
    resumo = f"Reputação {cor.lower()}" if situacao_cor != SEM_DADOS else cor
    if perto:
        resumo += ". Perto do limite: " + "; ".join(f"{m['nome']} {m['texto_valor'].split(' (')[0]} (limite {m['meta_texto'][4:]})" for m in perto)
    return {"marketplace": MERCADO_LIVRE, "conta": conta, "nivel": nivel, "reputacao": cor, "resumo": resumo, "metricas": metricas}


# ------------------------------------------------------------------ Shopee
def avaliar_shopee(loja: str, desempenho: dict) -> dict:
    """`desempenho` = campo response de /api/v2/account_health/get_shop_performance."""
    por_chave = {m.get("metric_name"): m for m in (desempenho or {}).get("metric_list") or []}
    metricas = []
    for chave, (nome, comparador, meta, unidade) in INDICADO.items():
        atual = (por_chave.get(chave) or {}).get("current_period")
        if atual is None:
            continue
        valor = float(atual)
        metricas.append({"grupo": "Vendedor Indicado", "chave": chave, "nome": nome, "valor": valor,
                         "texto_valor": f"{_num(valor)}{unidade}", "meta_texto": _texto_meta(comparador, meta, unidade),
                         "situacao": _situacao_contra_meta(valor, comparador, meta, _MARGEM_NOTA if chave == "shop_rating" else None)})
    for chave, (nome, unidade) in DESEMPENHO.items():
        m = por_chave.get(chave) or {}
        meta = m.get("target") or {}
        if m.get("current_period") is None or meta.get("value") is None:
            continue
        valor, comparador = float(m["current_period"]), str(meta.get("comparator") or "<=")
        metricas.append({"grupo": "Desempenho da loja", "chave": chave, "nome": nome, "valor": valor,
                         "texto_valor": f"{_num(valor)}{unidade}", "meta_texto": _texto_meta(comparador, float(meta["value"]), unidade),
                         "situacao": _situacao_contra_meta(valor, comparador, float(meta["value"]),
                                                           _MARGEM_NOTA if chave == "shop_rating" else None)})
    indicado = _pior(m["situacao"] for m in metricas if m["grupo"] == "Vendedor Indicado")
    geral = _pior(min(m["situacao"], ATENCAO, key=GRAVIDADE.__getitem__) for m in metricas if m["grupo"] == "Desempenho da loja")
    nivel = _pior([indicado, geral])
    geral_api = (desempenho or {}).get("overall_performance") or {}
    nota = NOTA_GERAL_SHOPEE.get(geral_api.get("rating"), "")
    falhas = [f"{rotulo} {geral_api[k]}" for k, rotulo in (("fulfillment_failed", "logística"), ("listing_failed", "anúncios"),
                                                          ("custom_service_failed", "atendimento")) if geral_api.get(k)]
    partes = []
    if indicado == FALHOU:
        partes.append("Vendedor Indicado em risco: " + "; ".join(m["nome"] for m in metricas if m["grupo"] == "Vendedor Indicado" and m["situacao"] == FALHOU))
    elif indicado == ATENCAO:
        partes.append("Vendedor Indicado perto do limite: " + "; ".join(m["nome"] for m in metricas if m["grupo"] == "Vendedor Indicado" and m["situacao"] == ATENCAO))
    elif indicado == OK:
        partes.append("Critérios do Vendedor Indicado em dia")
    fora = [m["nome"] for m in metricas if m["grupo"] == "Desempenho da loja" and m["situacao"] == FALHOU]
    if fora:
        partes.append("Fora da meta da Shopee: " + "; ".join(fora))
    if falhas:
        partes.append("Metas não cumpridas: " + ", ".join(falhas))
    return {"marketplace": SHOPEE, "conta": loja, "nivel": nivel, "reputacao": f"Nota geral Shopee: {nota}" if nota else "",
            "resumo": ". ".join(partes) or "Sem dados", "metricas": metricas}


def chip_da_conta(registro: dict) -> tuple[str, str]:
    """(titulo, detalhe) curtos para a pilula do painel compacto."""
    mk, conta = registro["marketplace"], registro["conta"]
    numero = str(conta).rsplit("_", 1)[-1]
    titulo = f"{'Mercado Livre' if mk == MERCADO_LIVRE else 'Shopee'} {numero}"
    metricas = registro.get("metricas") or []
    nivel = registro.get("nivel")
    if mk == MERCADO_LIVRE:
        cor = (registro.get("reputacao") or "sem reputação").lower()
        piores = [m for m in metricas if m["situacao"] != OK]
        if piores:
            m = max(piores, key=lambda x: GRAVIDADE[x["situacao"]])
            return titulo, f"{cor} · {m['nome'].lower()} {m['texto_valor'].split(' (')[0]}"
        return titulo, f"{cor} · tudo certo" if nivel == OK else cor
    indicado = [m for m in metricas if m["grupo"] == "Vendedor Indicado" and m["situacao"] != OK]
    if indicado:
        m = max(indicado, key=lambda x: GRAVIDADE[x["situacao"]])
        return titulo, f"Indicado: {m['nome'].lower()} {m['texto_valor']}"
    fora = [m for m in metricas if m["situacao"] == FALHOU]
    if fora:
        return titulo, f"Indicado em dia · {fora[0]['nome'].lower()} fora da meta"
    return titulo, "Indicado em dia" if nivel != SEM_DADOS else "sem dados"


# ------------------------------------------------------------------ coleta, comparacao e aviso
def coletar(config, fabrica_ml=None, fabrica_shopee=None) -> tuple[list[dict], list[str]]:
    """Um retrato por conta. Conta que falhou na coleta fica de fora (o retrato antigo permanece) e vai em `erros`."""
    registros, erros = [], []
    if config.ml_ativo:
        if fabrica_ml is None:
            from ml_client import MLClient as fabrica_ml
        for conta in config.ml_contas:
            try:
                registros.append(avaliar_ml(conta, fabrica_ml(conta).obter_reputacao()))
            except Exception as exc:
                erros.append(f"ML {conta}: {type(exc).__name__}: {exc}")
    if config.shopee_ativo:
        if fabrica_shopee is None:
            from shopee_client import ShopeeClient

            def fabrica_shopee(loja):
                return ShopeeClient(loja, ambiente=config.shopee_ambiente)
        for loja in config.shopee_lojas:
            try:
                registros.append(avaliar_shopee(loja, fabrica_shopee(loja).obter_desempenho_loja()))
            except Exception as exc:
                erros.append(f"Shopee {loja}: {type(exc).__name__}: {exc}")
    return registros, erros


def pioras(anterior: dict | None, novo: dict) -> list[str]:
    """Frases dos avisos: a conta piorou de situacao, ou (sem retrato anterior) ja chegou em risco."""
    nome = nome_da_conta(novo["marketplace"], novo["conta"])
    gravidade_nova = GRAVIDADE[novo["nivel"]]
    if anterior is None:
        return [f"{nome} está EM RISCO. {novo['resumo']}"] if novo["nivel"] == FALHOU else []
    if gravidade_nova <= GRAVIDADE.get(anterior.get("nivel"), -1):
        return []
    antes = {m["chave"] + "|" + m["grupo"]: m["situacao"] for m in anterior.get("metricas") or []}
    piores = [f"{m['nome']} {m['texto_valor'].split(' (')[0]} ({m['meta_texto']})" for m in novo["metricas"]
              if GRAVIDADE[m["situacao"]] > GRAVIDADE.get(antes.get(m["chave"] + "|" + m["grupo"], OK), 0)]
    detalhe = ": " + "; ".join(piores[:4]) if piores else ""
    return [f"{nome} passou para {ROTULO[novo['nivel']].upper()}{detalhe}"]


def executar(config, repo, notificador=None, fabrica_ml=None, fabrica_shopee=None) -> dict:
    """Coleta, grava o retrato de cada conta e avisa as pioras. Devolve um resumo para o log."""
    registros, erros = coletar(config, fabrica_ml, fabrica_shopee)
    anteriores = {(r["marketplace"], r["conta"]): r for r in repo.obter_saude()}
    avisos = []
    agora = datetime.now(timezone.utc).isoformat()
    for reg in registros:
        avisos += pioras(anteriores.get((reg["marketplace"], reg["conta"])), reg)
        repo.salvar_saude({**reg, "atualizado_em": agora})
    enviado = False
    if avisos and notificador is not None:
        try:
            notificador.avisar_texto("Saúde das contas: " + " | ".join(avisos))
            enviado = True
        except Exception as exc:  # aviso e um extra: o retrato ja foi gravado
            logger.warning("Nao consegui avisar a piora da saude das contas: %s", exc)
    return {"contas": len(registros), "erros": erros, "avisos": avisos, "enviado": enviado}
