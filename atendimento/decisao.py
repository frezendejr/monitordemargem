"""Decide se uma resposta rascunhada pode ir sozinha ou precisa de revisao humana."""

from __future__ import annotations

from dataclasses import dataclass

from atendimento import checagens
from atendimento.cerebro import Analise
from atendimento.config import Config
from atendimento.modelos import CATEGORIA_NUNCA_AUTO

_ROTULO_CHECAGEM = {
    checagens.VAZIA: "resposta vazia",
    checagens.PRECO: "cita preco, cupom ou desconto",
    checagens.LINK: "contem link",
    checagens.CULPA: "assume culpa",
    checagens.FORA_DA_PLATAFORMA: "leva o cliente para fora da plataforma",
    checagens.FRASE_PROIBIDA: "usa frase proibida",
}


@dataclass(frozen=True)
class Decisao:
    enviar_sozinho: bool
    motivos: tuple[str, ...]  # por que foi para a fila (vazio quando enviar_sozinho)


def decidir(analise: Analise, modo: str, config: Config) -> Decisao:
    """Envia sozinho SO se TODAS as condicoes valem: categoria em modo 'auto' (e nunca 'outro'),
    confianca >= minima, sem nota interna e sem nenhuma checagem de codigo reprovada.
    Qualquer outra situacao vai para a fila, com os motivos listados para quem revisa."""
    motivos: list[str] = []
    if analise.categoria == CATEGORIA_NUNCA_AUTO:
        motivos.append('categoria "outro" sempre passa por revisao')
    elif modo != "auto":
        motivos.append("categoria ainda em modo revisar")
    if analise.confianca < config.confianca_minima:
        motivos.append(f"confianca {analise.confianca:.2f} abaixo de {config.confianca_minima:.2f}")
    if analise.nota_interna.strip():
        motivos.append("o agente deixou nota interna")
    motivos.extend(f"checagem: {_ROTULO_CHECAGEM.get(f, f)}" for f in analise.falhas)
    return Decisao(not motivos, tuple(motivos))
