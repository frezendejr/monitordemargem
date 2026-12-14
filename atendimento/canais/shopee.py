"""Shopee (Seller Chat): le conversas nao lidas e envia a resposta."""

from __future__ import annotations

import logging
import time
from datetime import datetime

from atendimento.canais.base import Entrada
from atendimento.prazo import FUSO_BRASILIA, para_iso_utc

logger = logging.getLogger(__name__)

CANAL = "shopee"
_TIPOS_FOTO = {"image", "image_with_text", "video"}
MAX_HISTORICO = 10
JANELA_PEDIDOS_DIAS = 14      # a Shopee limita a consulta de pedidos a 15 dias
MAX_PEDIDOS = 300
TTL_PEDIDOS_S = 10 * 60
STATUS_PEDIDO = {
    "UNPAID": "aguardando pagamento", "READY_TO_SHIP": "pronto para envio, aguardando coleta", "PROCESSED": "em separação para envio",
    "SHIPPED": "enviado", "COMPLETED": "concluído", "IN_CANCEL": "em cancelamento", "CANCELLED": "cancelado", "TO_RETURN": "em devolução",
}
URL_FOTO = "https://down-br.img.susercontent.com/file/"
URL_ANUNCIO = "https://shopee.com.br/product/{shop_id}/{item_id}"


def url_da_foto(codigo) -> str:
    """Codigo da imagem da Shopee (ou URL pronta) -> URL. Vazio se nao der."""
    codigo = str(codigo or "").split(",")[0].strip()
    if not codigo:
        return ""
    return codigo if codigo.startswith("http") else URL_FOTO + codigo


def _data_epoch(valor) -> str:
    """Segundos desde 1970 -> 'dd/mm/aaaa' (Brasilia). Vazio se nao for numero."""
    try:
        return datetime.fromtimestamp(float(valor), FUSO_BRASILIA).strftime("%d/%m/%Y") if valor else ""
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def extrair_cartoes(mensagens: list[dict]) -> dict:
    """Cartoes que a Shopee poe na conversa (produto, pedido, rastreio). O mais recente de cada tipo vale.
    Devolve so o que existe: item_id, shop_id, order_sn, foto, entrega {ultima_atualizacao, em, previsao}."""
    achado: dict = {}
    for m in mensagens:
        tipo = str(m.get("message_type") or "")
        c = m.get("content")
        if not isinstance(c, dict):
            continue
        if tipo in ("item", "product") and c.get("item_id"):
            achado["item_id"] = str(c["item_id"])
            if c.get("shop_id"):
                achado["shop_id"] = str(c["shop_id"])
        elif tipo == "order" and c.get("order_sn"):
            achado["order_sn"] = str(c["order_sn"])
        elif tipo == "logistics_card":
            comum = c.get("common_info") or {}
            rastreio = c.get("logistic_tracking_info") or {}
            imagens = comum.get("item_image") or []
            if foto := url_da_foto(imagens[0] if imagens else ""):
                achado["foto"] = foto
            entrega = {k: v for k, v in {
                "ultima_atualizacao": str(rastreio.get("latest_tracking_info") or "").strip(),
                "em": _data_epoch(rastreio.get("latest_tracking_time")),
                "previsao": _data_epoch(rastreio.get("estimate_delivery_time")),
            }.items() if v}
            if entrega:
                achado["entrega"] = entrega
    return achado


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
    cartoes = extrair_cartoes(mensagens)
    return Entrada(
        canal=CANAL,
        conta=loja,
        ref_externa=conversa_id,
        ultima_msg_id=str(mensagens[-1].get("message_id")),
        destinatario=comprador,
        texto_cliente=texto_cliente,
        contexto={"historico": historico, "cliente_enviou_foto": foto_na_cauda or foto_no_historico,
                  **cartoes,
                  **({"recebida_em": r} if (r := para_iso_utc(mensagens[-1].get("created_timestamp"))) else {})},
    )


class ColetorShopee:
    def __init__(self, cliente, loja: str):
        self.cliente = cliente
        self.loja = loja
        self._anuncios: dict[str, dict] = {}
        self._pedidos: tuple[float, dict[str, dict]] | None = None

    def _anuncio(self, item_id: str, shop_id: str = "") -> dict:
        """Titulo, foto e link do anuncio (guardado na memoria; em erro devolve vazio e tenta de novo depois)."""
        if item_id in self._anuncios:
            return self._anuncios[item_id]
        try:
            dados = self.cliente.obter_anuncio_basico(item_id)
        except Exception as exc:  # sem o anuncio ainda da pra responder, so com menos contexto
            logger.warning("[%s] Nao consegui o anuncio %s: %s", self.loja, item_id, exc)
            return {}
        achado = {k: v for k, v in {
            "produto": str(dados.get("item_name") or "").strip(),
            "foto": url_da_foto(((dados.get("image") or {}).get("image_url_list") or [""])[0]),
            "link": URL_ANUNCIO.format(shop_id=shop_id, item_id=item_id) if shop_id else "",
        }.items() if v}
        self._anuncios[item_id] = achado
        return achado

    def _pedidos_por_comprador(self) -> dict[str, dict]:
        """Pedido mais recente de cada comprador nos ultimos 14 dias {comprador: {item_id, status}}. Guardado por 10 min."""
        if self._pedidos and time.monotonic() - self._pedidos[0] < TTL_PEDIDOS_S:
            return self._pedidos[1]
        por_comprador: dict[str, dict] = {}
        try:
            fim = int(time.time())
            sns, cursor = [], ""
            for _ in range(5):
                resp = (self.cliente.obter_lista_pedidos(fim - JANELA_PEDIDOS_DIAS * 86400, fim, cursor, time_range_field="create_time")
                        .get("response") or {})
                sns += [o["order_sn"] for o in resp.get("order_list") or [] if o.get("order_sn")]
                cursor = resp.get("next_cursor") or ""
                if not resp.get("more") or not cursor:
                    break
            recentes: dict[str, int] = {}
            for i in range(0, min(len(sns), MAX_PEDIDOS), 50):
                for o in self.cliente.obter_pedidos_detalhados(sns[i:i + 50]):
                    comprador, criado = str(o.get("buyer_user_id") or ""), int(o.get("create_time") or 0)
                    itens = o.get("item_list") or []
                    if comprador and itens and criado >= recentes.get(comprador, -1):
                        recentes[comprador] = criado
                        por_comprador[comprador] = {"item_id": str(itens[0].get("item_id") or ""),
                                                    "status": STATUS_PEDIDO.get(str(o.get("order_status") or ""), "")}
        except Exception as exc:  # e um extra: sem ele a mensagem ainda e coletada
            logger.warning("[%s] Nao consegui os pedidos recentes: %s", self.loja, exc)
        self._pedidos = (time.monotonic(), por_comprador)
        return por_comprador

    def _enriquecer(self, contexto: dict, comprador: str = "", shop_da_conversa: str = "") -> None:
        """Preenche produto/foto/link a partir do cartao de produto ou de pedido da conversa; sem cartao,
        usa o pedido mais recente do comprador (so se existirem)."""
        if not contexto.get("item_id") and not contexto.get("order_sn") and comprador:
            pedido = self._pedidos_por_comprador().get(str(comprador))
            if pedido and pedido["item_id"]:
                contexto["item_id"] = pedido["item_id"]
                contexto.setdefault("shop_id", shop_da_conversa)
                if pedido["status"] and not contexto.get("entrega"):
                    contexto["entrega"] = {"ultima_atualizacao": "Pedido " + pedido["status"]}
        item_id, shop_id = contexto.get("item_id"), contexto.get("shop_id", "")
        if not item_id and contexto.get("order_sn"):
            try:
                pedido = (self.cliente.obter_detalhe_pedido(contexto["order_sn"]).get("response") or {}).get("order_list") or [{}]
                itens = pedido[0].get("item_list") or []
            except Exception as exc:
                logger.warning("[%s] Nao consegui o pedido %s: %s", self.loja, contexto["order_sn"], exc)
                itens = []
            if itens:
                item_id = contexto["item_id"] = str(itens[0].get("item_id") or "")
        if item_id:
            for chave, valor in self._anuncio(str(item_id), str(shop_id)).items():
                contexto.setdefault(chave, valor)
        contexto.pop("order_sn", None)  # so servia para achar o produto
        contexto.pop("shop_id", None)

    def coletar(self) -> list[Entrada]:
        entradas = []
        for conversa in self.cliente.listar_conversas_nao_lidas():
            mensagens = self.cliente.obter_mensagens_conversa(str(conversa.get("conversation_id")))
            entrada = montar_entrada(self.loja, conversa, mensagens)
            if entrada:
                self._enriquecer(entrada.contexto, entrada.destinatario, str(conversa.get("shop_id") or ""))
                entradas.append(entrada)
        return entradas

    def enviar(self, ref_externa: str, destinatario: str, ultima_msg_id: str, texto: str) -> None:
        self.cliente.enviar_mensagem(destinatario, texto)
        try:  # marcar como lida e so conveniencia: nao pode transformar um envio feito em erro
            self.cliente.marcar_conversa_lida(ref_externa, ultima_msg_id)
        except Exception as exc:
            logger.warning("[%s] Mensagem enviada, mas nao consegui marcar a conversa %s como lida: %s",
                           self.loja, ref_externa, exc)
