"""Calculadora de preco de venda por marketplace: informa o custo do produto e
devolve o preco a cadastrar pra bater o lucro desejado.

Cada marketplace e so um conjunto de regras (`Marketplace`): comissao %, tarifa
fixa em R$ por unidade e Ads padrao. O motor e o mesmo pra todos:

    P * (1 - imposto - ads - outros - comissao) - (custo + tarifa_fixa) = lucro

Hoje so a Temu esta cadastrada (vendedor local Brasil: sem comissao e sem frete;
o preco base cadastrado e o que o vendedor recebe, antes dos impostos). Os
demais entram em MARKETPLACES. Tarifas que variam com o preco (DBA da Amazon,
tarifa fixa do Mercado Livre abaixo de R$ 79) pedem um passo a mais no motor -
ver amazon_dba.py - e ficam pra quando esses canais entrarem.

Spec de origem: precificacao-temu-spec.md (artefato "Precificacao Temu").
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Marketplace:
    nome: str
    comissao_pct: float = 0.0
    tarifa_fixa: float = 0.0  # R$ por unidade (frete/tarifa fixa pagos pelo vendedor)
    ads_pct_padrao: float = 0.0
    imposto_pct_padrao: float = 9.0  # alíquota fixa do negócio; editável na tela
    embalagem_padrao: float = 0.0  # R$/un fixo; editável na tela
    etiquetas_padrao: float = 0.0  # R$/un fixo (etiquetas e adesivos); editável na tela
    arredondar_padrao: str = "99"  # "0" (não arredondar), "90" ou "99"
    observacao: str = ""  # linha final do resumo pra WhatsApp


MARKETPLACES: dict[str, Marketplace] = {
    "temu": Marketplace(
        nome="Temu",
        comissao_pct=0.0,
        tarifa_fixa=0.0,
        # Ads por CPC e campanhas de desconto: liberacao pra vendedor local no
        # Brasil ainda nao confirmada, por isso a reserva de 8% sobre o preco base.
        ads_pct_padrao=8.0,
        imposto_pct_padrao=9.0,
        embalagem_padrao=1.50,
        etiquetas_padrao=0.30,
        arredondar_padrao="99",
        observacao="Sem comissão e sem frete; repasse em D+7 após a entrega.",
    ),
}


def padroes_efetivos(mkt: Marketplace, salvo: dict | None = None) -> dict:
    """Valores iniciais dos custos fixos: o que o time salvou (tabela
    margin_monitor_precificacao_padroes) por cima dos padroes do codigo.
    Campo salvo ausente/invalido cai no padrao do codigo."""
    salvo = salvo or {}

    def pegar(campo: str, padrao: float) -> float:
        v = salvo.get(campo)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return float(padrao)
        return v if math.isfinite(v) and v >= 0 else float(padrao)

    arr = str(salvo.get("arredondar") or mkt.arredondar_padrao)
    return {
        "imp": pegar("imposto_pct", mkt.imposto_pct_padrao),
        "ads": pegar("ads_pct", mkt.ads_pct_padrao),
        "ext": pegar("outros_pct", 0.0),
        "emb": pegar("embalagem", mkt.embalagem_padrao),
        "etq": pegar("etiquetas", mkt.etiquetas_padrao),
        "arr": arr if arr in ("0", "90", "99") else mkt.arredondar_padrao,
    }


@dataclass(frozen=True)
class Entrada:
    custo: float  # custo unitario total (compra + embalagem + etiquetas + extras)
    imposto_pct: float
    ads_pct: float
    outros_pct: float
    comissao_pct: float = 0.0
    tarifa_fixa: float = 0.0
    modo_lucro: str = "pct"  # "pct" (margem sobre o preco) ou "brl" (R$ por unidade)
    lucro: float = 20.0
    arredondar: str = "0"  # "0" nao arredonda, "90" ou "99" sobe pro final ,90/,99


@dataclass(frozen=True)
class Resultado:
    preco: float  # ja arredondado
    preco_exato: float  # antes do arredondamento
    preco_minimo: float  # lucro zero
    custo: float
    tarifa_fixa: float
    impostos: float
    ads: float
    outros: float
    comissao: float
    lucro: float
    margem: float  # lucro / preco (0..1)
    markup: float  # preco / custo


class ErroPrecificacao(Exception):
    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo


MSG_CUSTO = "Informe o custo do produto para calcular o preço base."
MSG_SOMA = (
    "Imposto, Ads, outros custos e margem somam 100% ou mais do preço. "
    "Reduza algum deles para chegar a um preço possível."
)


def num(texto) -> float:
    """Aceita '1.234,56', '1234,56', '1234.56', 'R$ 10', '9%'. Vazio/invalido = 0."""
    s = re.sub(r"[rR$\s%]", "", str(texto if texto is not None else ""))
    if not s:
        return 0.0
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif s.count(".") > 1 or re.search(r"\.\d{3}$", s):
        s = s.replace(".", "")
    try:
        n = float(s)
    except ValueError:
        return 0.0
    return n if math.isfinite(n) else 0.0


def r2(x: float) -> float:
    return math.floor(x * 100 + 0.5 + 1e-9) / 100


def arredondar_preco(p: float, modo: str) -> float:
    if not p > 0:
        return p
    if modo in ("90", "99"):
        v = math.floor(p) + int(modo) / 100
        if v < r2(p) - 1e-9:
            v += 1
        return r2(v)
    return r2(p)


def _fracoes(e: Entrada) -> tuple[float, float, float, float]:
    return e.imposto_pct / 100, e.ads_pct / 100, e.outros_pct / 100, e.comissao_pct / 100


def detalhar(preco: float, e: Entrada, preco_exato: float | None = None, preco_minimo: float = 0.0) -> Resultado:
    """Composicao de um preco P: o que vai pra imposto, Ads, comissao etc. e o lucro que sobra."""
    t, a, o, c = _fracoes(e)
    impostos, ads, outros, comissao = preco * t, preco * a, preco * o, preco * c
    lucro = preco - e.custo - e.tarifa_fixa - impostos - ads - outros - comissao
    return Resultado(
        preco=preco,
        preco_exato=preco if preco_exato is None else preco_exato,
        preco_minimo=preco_minimo,
        custo=e.custo,
        tarifa_fixa=e.tarifa_fixa,
        impostos=impostos,
        ads=ads,
        outros=outros,
        comissao=comissao,
        lucro=lucro,
        margem=lucro / preco if preco > 0 else 0.0,
        markup=preco / e.custo if e.custo > 0 else 0.0,
    )


def _fixo(e: Entrada) -> float:
    t, a, o, c = _fracoes(e)
    return 1 - t - a - o - c


def calcular(e: Entrada) -> Resultado:
    """Preco que entrega o lucro desejado. Levanta ErroPrecificacao('custo'|'soma')."""
    if not e.custo > 0:
        raise ErroPrecificacao("custo", MSG_CUSTO)
    fixo = _fixo(e)
    if fixo <= 0:
        raise ErroPrecificacao("soma", MSG_SOMA)
    base = e.custo + e.tarifa_fixa
    preco_minimo = base / fixo
    if e.modo_lucro == "pct":
        k = fixo - e.lucro / 100
        if k <= 0:
            raise ErroPrecificacao("soma", MSG_SOMA)
        exato = base / k
    else:
        exato = (base + e.lucro) / fixo
    return detalhar(arredondar_preco(exato, e.arredondar), e, exato, preco_minimo)


def cenario(margem: float, e: Entrada) -> Resultado | None:
    """Preco pra uma margem-alvo (0..1) sobre o preco; None se for impossivel."""
    k = _fixo(e) - margem
    if k <= 0 or not e.custo > 0:
        return None
    exato = (e.custo + e.tarifa_fixa) / k
    return detalhar(arredondar_preco(exato, e.arredondar), e, exato, (e.custo + e.tarifa_fixa) / _fixo(e))


def status_simulacao(simulado: Resultado, desejado: Resultado) -> str:
    """'prejuizo' | 'abaixo' | 'ok' pro preco simulado frente ao preco desejado."""
    if simulado.lucro < 0:
        return "prejuizo"
    if simulado.preco < desejado.preco:
        return "abaixo"
    return "ok"


# ---------------------------------------------------------------------------
# Formatacao pt-BR
# ---------------------------------------------------------------------------


def brl(x: float) -> str:
    if abs(x) < 0.005:  # evita "R$ -0,00"
        x = 0.0
    return "R$ " + f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def pct1(frac: float) -> str:
    if abs(frac) < 0.0005:  # evita "-0,0%"
        frac = 0.0
    return f"{frac * 100:.1f}".replace(".", ",") + "%"


def pct_num(valor: float) -> str:
    """9 -> '9', 8.5 -> '8,5' (pra rotulos como 'Impostos (9%)')."""
    return f"{valor:g}".replace(".", ",")


def resumo_whatsapp(nome: str, mkt: Marketplace, e: Entrada, r: Resultado) -> str:
    linhas = [
        f"*Precificação {mkt.nome}: {nome or 'produto'}*",
        f"Custo do produto: {brl(r.custo)}",
    ]
    if r.tarifa_fixa > 0:
        linhas.append(f"Tarifa fixa: {brl(r.tarifa_fixa)}")
    if r.comissao > 0:
        linhas.append(f"Comissão ({pct_num(e.comissao_pct)}%): {brl(r.comissao)}")
    linhas.append(f"Impostos ({pct_num(e.imposto_pct)}%): {brl(r.impostos)}")
    if r.ads > 0:
        linhas.append(f"Ads e campanhas ({pct_num(e.ads_pct)}%): {brl(r.ads)}")
    if r.outros > 0:
        linhas.append(f"Outros custos ({pct_num(e.outros_pct)}%): {brl(r.outros)}")
    linhas.append(f"Lucro: {brl(r.lucro)} ({pct1(r.margem)})")
    linhas.append(f"*Preço base para cadastrar: {brl(r.preco)}*")
    if mkt.observacao:
        linhas.append(mkt.observacao)
    return "\n".join(linhas)
