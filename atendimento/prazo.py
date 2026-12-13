"""Prazo de resposta: quando a mensagem chegou e se ja passou do prazo."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

FUSO_BRASILIA = timezone(timedelta(hours=-3))


def _normalizar_iso(texto: str) -> str:
    """'Z' vira +00:00 e a fracao de segundo fica com 6 digitos (o ML manda 9, e o Python 3.10 nao aceita)."""
    texto = texto.strip().replace("Z", "+00:00")
    return re.sub(r"(\.\d{6})\d+", r"\1", re.sub(r"\.(\d{1,5})(?=[+-]|$)", lambda m: "." + m.group(1).ljust(6, "0"), texto))


def para_iso_utc(valor) -> str:
    """ISO 8601 (com ou sem fuso; sem fuso = horario de Brasilia) ou epoch em segundos/milissegundos -> ISO em UTC.
    Texto vazio ou invalido -> ''."""
    if valor in (None, "", 0):
        return ""
    try:
        if isinstance(valor, (int, float)):
            seg = float(valor) / (1000 if valor > 1e11 else 1)
            dt = datetime.fromtimestamp(seg, timezone.utc)
        else:
            dt = datetime.fromisoformat(_normalizar_iso(str(valor)))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=FUSO_BRASILIA)
    except (ValueError, OSError, OverflowError):
        return ""
    return dt.astimezone(timezone.utc).isoformat()


def horas_desde(recebida_em: str | None, agora: datetime | None = None) -> float | None:
    """Horas decorridas desde `recebida_em` (ISO). None se nao houver data."""
    if not recebida_em:
        return None
    try:
        dt = datetime.fromisoformat(_normalizar_iso(str(recebida_em)))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return ((agora or datetime.now(timezone.utc)) - dt).total_seconds() / 3600


def vencida(recebida_em: str | None, prazo_horas: float, agora: datetime | None = None) -> bool:
    """True so quando ha data e ela passou do prazo (sem data, nunca vence: nao descartamos no escuro)."""
    h = horas_desde(recebida_em, agora)
    return h is not None and h > prazo_horas
