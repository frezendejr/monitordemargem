"""Tipos comuns da coleta/envio."""

from __future__ import annotations

from dataclasses import dataclass, field


class ErroEnvio(Exception):
    """O envio nao foi feito (canal desligado, texto invalido ou a API recusou)."""


@dataclass(frozen=True)
class Entrada:
    """Uma mensagem de cliente que espera resposta, ja normalizada.

    ref_externa / destinatario guardam o que o envio precisa depois:
      shopee       -> conversation_id / id do comprador
      ml_pergunta  -> id da pergunta   / id de quem perguntou
      ml_mensagem  -> caminho do recurso (ex.: /packs/1/sellers/2) / id do destinatario da resposta
    ultima_msg_id (junto com canal e conta) e a chave que evita processar a mesma mensagem duas vezes.
    """

    canal: str
    conta: str
    ref_externa: str
    ultima_msg_id: str
    destinatario: str
    texto_cliente: str
    contexto: dict = field(default_factory=dict)

    def como_registro(self) -> dict:
        """Formato aceito por Repositorio.inserir_mensagem (antes da analise do Claude)."""
        return {
            "canal": self.canal,
            "conta": self.conta,
            "ref_externa": self.ref_externa,
            "ultima_msg_id": self.ultima_msg_id,
            "destinatario": self.destinatario,
            "contexto": self.contexto,
            "texto_cliente": self.texto_cliente,
        }


@dataclass
class Coleta:
    entradas: list[Entrada] = field(default_factory=list)
    erros: list[str] = field(default_factory=list)  # um texto por conta que falhou
