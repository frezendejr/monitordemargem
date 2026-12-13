"""Shopee (Seller Chat): le conversas nao lidas e envia a resposta."""

from __future__ import annotations

import logging

from atendimento.canais.base import Entrada
from atendimento.prazo import para_iso_utc

logger = logging.getLogger(__name__)

CANAL = "shopee"
_TIPOS_FOTO = {"image", "image_with_text", "video"}
MAX_HISTORICO = 10


def _texto_e_foto(msg: dict) -> tuple[str, bool]:
    """(texto, tem_foto) de uma mensagem do chat. Figurinha, cartao de produto/pedido: sem texto."""
    conteudo = msg.get("content") or {}
    if not isinstance(conteudo, dict):
        conteudo = {}
    tipo = str(msg.get("message_type") or "")
    texto = str(conteudo.get("text") or "").strip()
    foto = tipo in _TIPOS_FOTO or bool(conteudo.get("image_url"))
    return texto, foto


def montar_entrada(loja: str, conversa: dict, mensagens: list[dict]) -> Entrada | None:
    """Junta as ultimas mensagens seguidas do comprador numa unica Entrada.
    None se a ultima mensagem nao for do comprador ou nao tiver texto nem foto (ex.: so figurinha)."""
    if not mensagens:
        return None
    comprador = str(conversa.get("to_id") or "")
    conversa_id = str(conversa.get("conversation_id") or "")
    if not comprador or not conversa_id:
        return None

    def do_cliente(m: dict) -> bool:
        return str(m.get("from_id")) == comprador

    if not do_cliente(mensagens[-1]):
        return None  # ja respondida (por nos ou pela equipe no app)

    inicio_cauda = len(mensagens)
    while inicio_cauda > 0 and do_cliente(mensagens[inicio_cauda - 1]):
        inicio_cauda -= 1
    cauda, antes = mensagens[inicio_cauda:], mensagens[:inicio_cauda]

    textos, foto_na_cauda = [], False
    for m in cauda:
        texto, foto = _texto_e_foto(m)
        if texto:
            textos.append(texto)
        foto_na_cauda = foto_na_cauda or foto
    if not textos and not foto_na_cauda:
        return None

    foto_no_historico = any(_texto_e_foto(m)[1] for m in antes if do_cliente(m))
    historico = []
    for m in antes[-MAX_HISTORICO:]:
        texto, _ = _texto_e_foto(m)
        if texto:
            historico.append({"de": "cliente" if do_cliente(m) else "loja", "texto": texto})

    texto_cliente = "\n".join(textos) if textos else "(o cliente enviou apenas uma foto, sem texto)"
    return Entrada(
        canal=CANAL,
        conta=loja,
        ref_externa=conversa_id,
        ultima_msg_id=str(mensagens[-1].get("message_id")),
        destinatario=comprador,
        texto_cliente=texto_cliente,
        contexto={"historico": historico, "cliente_enviou_foto": foto_na_cauda or foto_no_historico,
                  **({"recebida_em": r} if (r := para_iso_utc(mensagens[-1].get("created_timestamp"))) else {})},
    )


class ColetorShopee:
    def __init__(self, cliente, loja: str):
        self.cliente = cliente
        self.loja = loja

    def coletar(self) -> list[Entrada]:
        entradas = []
        for conversa in self.cliente.listar_conversas_nao_lidas():
            mensagens = self.cliente.obter_mensagens_conversa(str(conversa.get("conversation_id")))
            entrada = montar_entrada(self.loja, conversa, mensagens)
            if entrada:
                entradas.append(entrada)
        return entradas

    def enviar(self, ref_externa: str, destinatario: str, ultima_msg_id: str, texto: str) -> None:
        self.cliente.enviar_mensagem(destinatario, texto)
        try:  # marcar como lida e so conveniencia: nao pode transformar um envio feito em erro
            self.cliente.marcar_conversa_lida(ref_externa, ultima_msg_id)
        except Exception as exc:
            logger.warning("[%s] Mensagem enviada, mas nao consegui marcar a conversa %s como lida: %s",
                           self.loja, ref_externa, exc)
