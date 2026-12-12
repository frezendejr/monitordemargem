"""Ordem da fila de revisao do painel: erros primeiro, depois as pendentes mais antigas."""

from __future__ import annotations


def ordenar_fila(mensagens: list[dict]) -> list[dict]:
    """So considera status 'erro' e 'pendente'. Erros no topo (o envio falhou e o cliente esta
    sem resposta), depois pendentes; dentro de cada grupo, a mais antiga primeiro."""
    ordem = {"erro": 0, "pendente": 1}
    itens = [m for m in mensagens if m.get("status") in ordem]
    return sorted(itens, key=lambda m: (ordem[m["status"]], m.get("criado_em") or "", m.get("id") or 0))


def listar_fila(repo, limite: int = 200) -> list[dict]:
    return ordenar_fila(repo.listar_mensagens("erro", limite) + repo.listar_mensagens("pendente", limite))
