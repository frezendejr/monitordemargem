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


@dataclass(frozen=True)
class Config:
    modelo: str = "claude-sonnet-5-5"
    shopee_ativo: bool = True
    ml_ativo: bool = True
    ml_agent_user_id: str = ""  # ID do agente do ML Brasil (mensagens pos-venda mediadas)
    intervalo_segundos: int = 60
    min_revisoes: int = 20
    taxa_aprovacao: float = 0.9
    confianca_minima: float = 0.8
    promocao_automatica: bool = True

    @classmethod
    def do_ambiente(cls, env: dict | None = None) -> "Config":
        e = os.environ if env is None else env
        return cls(
            modelo=e.get("MODELO") or cls.modelo,
            shopee_ativo=_bool(e.get("SHOPEE_ATIVO"), True),
            ml_ativo=_bool(e.get("ML_ATIVO"), True),
            ml_agent_user_id=e.get("ML_AGENT_USER_ID", ""),
            intervalo_segundos=int(_num(e.get("INTERVALO_SEGUNDOS"), 60)),
            min_revisoes=int(_num(e.get("MIN_REVISOES"), 20)),
            taxa_aprovacao=_num(e.get("TAXA_APROVACAO"), 0.9),
            confianca_minima=_num(e.get("CONFIANCA_MINIMA"), 0.8),
            promocao_automatica=_bool(e.get("PROMOCAO_AUTOMATICA"), True),
        )
