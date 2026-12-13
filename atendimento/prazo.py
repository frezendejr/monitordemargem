"""Prazo de resposta: quando a mensagem chegou e se ja passou do prazo."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

FUSO_BRASILIA = timezone(timedelta(hours=-3))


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
            dt = datetime.fromisoformat(str(valor).strip().replace("Z", "+00:00"))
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
        dt = datetime.fromisoformat(str(recebida_em).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return ((agora or datetime.now(timezone.utc)) - dt).total_seconds() / 3600


def vencida(recebida_em: str | None, prazo_horas: float, agora: datetime | None = None) -> bool:
    """True so quando ha data e ela passou do prazo (sem data, nunca vence: nao descartamos no escuro)."""
    h = horas_desde(recebida_em, agora)
    return h is not None and h > prazo_horas
