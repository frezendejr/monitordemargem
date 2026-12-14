"""Indicadores do painel: quanto o agente responde sozinho e quanto falta para zerar as pendencias.

- Autonomia = respostas enviadas pelo robo sem ninguem revisar / mensagens recebidas no periodo. NAO conta as descartadas
  (resolvidas direto no marketplace ou vencidas): nao dependem do agente. Pendentes contam como "precisou de gente".
- Pendencias = o que ainda esta na fila (pendente, com erro de envio ou aprovada esperando o envio, de qualquer data)
  contra o que foi resolvido no periodo (enviada, enviada automatica ou descartada).
Periodos em dias do calendario de Brasilia: hoje, ultimos 7 e ultimos 30 dias (contando hoje).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from atendimento.prazo import FUSO_BRASILIA, para_iso_utc

PERIODOS = {"hoje": "Hoje", "7d": "Últimos 7 dias", "30d": "Últimos 30 dias"}
_DIAS_ATRAS = {"hoje": 0, "7d": 6, "30d": 29}
ABERTAS = ("pendente", "erro", "aprovada")
RESOLVIDAS = ("enviada", "enviada_auto", "descartada")


def inicio_do_periodo(periodo: str, agora: datetime | None = None) -> datetime:
    """Meia-noite de Brasilia do primeiro dia do periodo, em UTC."""
    agora_br = (agora or datetime.now(timezone.utc)).astimezone(FUSO_BRASILIA)
    meia_noite = agora_br.replace(hour=0, minute=0, second=0, microsecond=0)
    return (meia_noite - timedelta(days=_DIAS_ATRAS[periodo])).astimezone(timezone.utc)


def quando(valor) -> datetime | None:
    iso = para_iso_utc(valor)
    return datetime.fromisoformat(iso) if iso else None


def calcular(linhas: list[dict], abertas: int, periodo_pendencias: str = "hoje", agora: datetime | None = None) -> dict:
    """`linhas`: resumo das mensagens criadas nos ultimos 30 dias (status, criado_em, resolvido_em).
    `abertas`: quantas estao na fila agora (qualquer data)."""
    autonomia = []
    for periodo, rotulo in PERIODOS.items():
        inicio = inicio_do_periodo(periodo, agora)
        recebidas = []
        for m in linhas:
            criada = quando(m.get("criado_em"))
            if m.get("status") != "descartada" and criada and criada >= inicio:
                recebidas.append(m)
        auto = sum(1 for m in recebidas if m.get("status") == "enviada_auto")
        total = len(recebidas)
        autonomia.append({"periodo": periodo, "rotulo": rotulo, "auto": auto, "humano": total - auto, "total": total,
                          "pct": auto / total if total else None})
    inicio = inicio_do_periodo(periodo_pendencias, agora)
    resolvidas = sum(1 for m in linhas if m.get("status") in RESOLVIDAS
                     and (quando(m.get("resolvido_em")) or quando(m.get("criado_em")) or inicio - timedelta(days=1)) >= inicio)
    universo = abertas + resolvidas
    return {
        "autonomia": autonomia,
        "pendencias": {"periodo": periodo_pendencias, "abertas": abertas, "resolvidas": resolvidas,
                       "pct": abertas / universo if universo else None},
    }
