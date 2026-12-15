"""Configuracao do agente, lida do ambiente (.env na VM). Reaproveita as
credenciais de Shopee/ML/Supabase que o resto do programa ja usa."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(valor: str | None, padrao: bool) -> bool:
    if valor is None or valor.strip() == "":
        return padrao
    return valor.strip().lower() in ("1", "true", "sim", "yes", "on")


def _num(valor: str | None, padrao: float) -> float:
    try:
        return float(valor) if valor not in (None, "") else padrao
    except ValueError:
        return padrao


def _lista(valor: str | None, padrao: tuple[str, ...]) -> tuple[str, ...]:
    itens = tuple(x.strip() for x in (valor or "").split(",") if x.strip())
    return itens or padrao


@dataclass(frozen=True)
class Config:
    modelo: str = "claude-sonnet-5-5"
    shopee_ativo: bool = True
    ml_ativo: bool = True
    ml_agent_user_id: str = ""  # ID do agente do ML Brasil (mensagens pos-venda mediadas)
    intervalo_segundos: int = 60
    min_revisoes: int = 10
    taxa_aprovacao: float = 0.9
    confianca_minima: float = 0.8
    promocao_automatica: bool = True
    # Maximo de mensagens novas analisadas por ciclo (protege custo/tempo quando ha fila acumulada)
    max_por_ciclo: int = 20
    # Contas que o agente atende (chaves do config.yaml). Uma conta sem token autorizado so gera
    # erro registrado no ciclo; nao derruba as outras.
    ml_contas: tuple[str, ...] = ("meli_conta_1", "meli_conta_2", "meli_conta_3", "meli_conta_4")
    shopee_lojas: tuple[str, ...] = ("shopee_1", "shopee_2")
    shopee_ambiente: str = "prod"
    # Mensagem mais velha que isso sai da fila (ja passou do prazo de responder). Sem data, nunca vence.
    prazo_resposta_horas: float = 24.0

    @classmethod
    def do_ambiente(cls, env: dict | None = None) -> "Config":
        e = os.environ if env is None else env
        return cls(
            modelo=e.get("MODELO") or cls.modelo,
            shopee_ativo=_bool(e.get("SHOPEE_ATIVO"), True),
            ml_ativo=_bool(e.get("ML_ATIVO"), True),
            ml_agent_user_id=e.get("ML_AGENT_USER_ID", ""),
            intervalo_segundos=int(_num(e.get("INTERVALO_SEGUNDOS"), 60)),
            min_revisoes=int(_num(e.get("MIN_REVISOES"), 10)),
            taxa_aprovacao=_num(e.get("TAXA_APROVACAO"), 0.9),
            confianca_minima=_num(e.get("CONFIANCA_MINIMA"), 0.8),
            promocao_automatica=_bool(e.get("PROMOCAO_AUTOMATICA"), True),
            max_por_ciclo=max(1, int(_num(e.get("MAX_POR_CICLO"), 20))),
            ml_contas=_lista(e.get("ML_CONTAS"), cls.ml_contas),
            shopee_lojas=_lista(e.get("SHOPEE_LOJAS"), cls.shopee_lojas),
            prazo_resposta_horas=max(1.0, _num(e.get("PRAZO_RESPOSTA_HORAS"), 24.0)),
            shopee_ambiente="test" if (e.get("SHOPEE_AMBIENTE") or "").strip().lower() == "test" else "prod",
        )
