"""Mercado Livre: perguntas publicas (ml_pergunta) e mensagens pos-venda (ml_mensagem)."""

from __future__ import annotations

import logging

from atendimento.canais.base import Entrada, ErroEnvio

logger = logging.getLogger(__name__)

MAX_HISTORICO = 10


def _texto(msg: dict) -> str:
    bruto = msg.get("text")
    if isinstance(bruto, dict):  # algumas respostas trazem {"plain": "..."}
        bruto = bruto.get("plain")
    return str(bruto or "").strip()


def _data(msg: dict) -> str:
    datas = msg.get("message_date") or {}
    return str(datas.get("created") or datas.get("received") or "")


def _usuario(parte) -> str:
    if isinstance(parte, dict):
        return str(parte.get("user_id") or parte.get("id") or "")
    return str(parte or "")


def montar_entrada_mensagem(conta: str, resource: str, mensagens: list[dict], vendedor_id: str,
                            agente_id: str) -> Entrada | None:
    """Entrada da conversa pos-venda: todas as mensagens seguidas do comprador no fim do historico.
    None se a ultima for nossa ou nao tiver texto nem anexo. Levanta ErroEnvio se o recurso for uma
    conversa mediada (/conversations/) e ML_AGENT_USER_ID nao estiver configurado."""
    mensagens = sorted(mensagens, key=_data)
    if not mensagens:
        return None

    def do_cliente(m: dict) -> bool:
        return _usuario(m.get("from")) != vendedor_id

    ultima = mensagens[-1]
    if not do_cliente(ultima):
        return None
    inicio = len(mensagens)
    while inicio > 0 and do_cliente(mensagens[inicio - 1]):
        inicio -= 1
    cauda, antes = mensagens[inicio:], mensagens[:inicio]

    textos = [t for t in (_texto(m) for m in cauda) if t]
    foto_cauda = any(m.get("message_attachments") for m in cauda)
    if not textos and not foto_cauda:
        return None

    if "/conversations/" in resource:
        if not agente_id:
            raise ErroEnvio(f"Conversa mediada ({resource}) exige ML_AGENT_USER_ID configurado")
        destinatario = agente_id
    else:
        destinatario = _usuario(ultima.get("from"))

    historico = [
        {"de": "cliente" if do_cliente(m) else "loja", "texto": _texto(m)}
        for m in antes[-MAX_HISTORICO:] if _texto(m)
    ]
    foto_antes = any(m.get("message_attachments") for m in antes if do_cliente(m))
    return Entrada(
        canal="ml_mensagem",
        conta=conta,
        ref_externa=resource,
        ultima_msg_id=str(ultima.get("id")),
        destinatario=destinatario,
        texto_cliente="\n".join(textos) if textos else "(o cliente enviou apenas um anexo, sem texto)",
        contexto={"historico": historico, "cliente_enviou_foto": foto_cauda or foto_antes},
    )


class ColetorML:
    def __init__(self, cliente, conta: str, agente_id: str = ""):
        self.cliente = cliente
        self.conta = conta
        self.agente_id = agente_id
        self._titulos: dict[str, str] = {}

    def _titulo(self, item_id: str) -> str:
        if item_id and item_id not in self._titulos:
            try:
                self._titulos[item_id] = str(self.cliente.obter_item(item_id).get("title") or "")
            except Exception as exc:  # sem o titulo ainda da pra responder, so com menos contexto
                logger.warning("[%s] Nao consegui o titulo do anuncio %s: %s", self.conta, item_id, exc)
                return ""
        return self._titulos.get(item_id, "")

    def coletar_perguntas(self) -> list[Entrada]:
        entradas = []
        for q in self.cliente.listar_perguntas_sem_resposta():
            texto = str(q.get("text") or "").strip()
            if not texto or q.get("id") is None:
                continue
            item_id = str(q.get("item_id") or "")
            contexto = {"historico": [], "cliente_enviou_foto": False}
            titulo = self._titulo(item_id)
            if titulo:
                contexto["produto"] = titulo
            entradas.append(Entrada(
                canal="ml_pergunta",
                conta=self.conta,
                ref_externa=str(q["id"]),
                ultima_msg_id=str(q["id"]),
                destinatario=_usuario(q.get("from")),
                texto_cliente=texto,
                contexto=contexto,
            ))
        return entradas

    def coletar_mensagens(self) -> list[Entrada]:
        entradas = []
        vendedor = str(self.cliente.obter_seller_id())
        for nao_lida in self.cliente.listar_mensagens_nao_lidas():
            resource = nao_lida.get("resource")
            if not resource:
                continue
            corpo = self.cliente.obter_mensagens(resource)
            mensagens = corpo.get("messages") or corpo.get("results") or []
            entrada = montar_entrada_mensagem(self.conta, resource, mensagens, vendedor, self.agente_id)
            if entrada:
                entradas.append(entrada)
        return entradas

    def coletar(self) -> list[Entrada]:
        return self.coletar_perguntas() + self.coletar_mensagens()

    def enviar(self, canal: str, ref_externa: str, destinatario: str, texto: str) -> None:
        if canal == "ml_pergunta":
            self.cliente.responder_pergunta(ref_externa, texto)
            return
        if not destinatario:
            raise ErroEnvio("Sem destinatario para a mensagem pos-venda")
        self.cliente.enviar_mensagem(ref_externa, destinatario, texto)
        try:  # conveniencia: a coleta le sem marcar como lida
            self.cliente.obter_mensagens(ref_externa, marcar_lida=True)
        except Exception as exc:
            logger.warning("[%s] Mensagem enviada, mas nao consegui marcar %s como lida: %s",
                           self.conta, ref_externa, exc)
