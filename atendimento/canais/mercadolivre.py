"""Mercado Livre: perguntas publicas (ml_pergunta) e mensagens pos-venda (ml_mensagem)."""

from __future__ import annotations

import logging
import re
import time

from atendimento.prazo import FUSO_BRASILIA, para_iso_utc
from atendimento.canais.base import Entrada, ErroEnvio

logger = logging.getLogger(__name__)

MAX_HISTORICO = 10
MAX_FICHA = 30
MAX_VARIACOES = 40
MAX_DESCRICAO = 1500


def foto_e_link(item: dict) -> dict:
    """{'foto': url https da primeira imagem, 'link': permalink} do anuncio (so o que existir)."""
    fotos = item.get("pictures") or []
    foto = str((fotos[0].get("secure_url") or fotos[0].get("url")) if fotos else item.get("secure_thumbnail") or item.get("thumbnail") or "")
    link = str(item.get("permalink") or "")
    return {**({"foto": foto.replace("http://", "https://", 1)} if foto else {}), **({"link": link} if link.startswith("http") else {})}


def ficha_do_item(item: dict) -> list[str]:
    """Linhas "Nome: valor" da ficha tecnica do anuncio (material, cor, salto...) e quais variacoes
    (tamanho/cor) ainda tem estoque. So disponibilidade, nunca quantidade."""
    linhas = []
    for a in item.get("attributes") or []:
        nome, valor = str(a.get("name") or "").strip(), str(a.get("value_name") or "").strip()
        if nome and valor and len(linhas) < MAX_FICHA:
            linhas.append(f"{nome}: {valor[:120]}")
    variacoes = item.get("variations") or []
    if variacoes and any("available_quantity" in v for v in variacoes):
        com_estoque = []
        for v in variacoes:
            if (v.get("available_quantity") or 0) <= 0:
                continue
            combo = " / ".join(
                f"{c.get('name')}: {c.get('value_name')}"
                for c in v.get("attribute_combinations") or [] if c.get("value_name")
            )
            if combo and combo not in com_estoque:
                com_estoque.append(combo)
        linhas.append("Variacoes com estoque: " + ("; ".join(com_estoque[:MAX_VARIACOES]) if com_estoque else "nenhuma"))
    elif not variacoes and item.get("available_quantity") is not None:
        linhas.append("Estoque: " + ("disponivel" if (item["available_quantity"] or 0) > 0 else "indisponivel"))
    return linhas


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
        contexto={"historico": historico, "cliente_enviou_foto": foto_cauda or foto_antes,
                  **({"recebida_em": r} if (r := para_iso_utc(_data(ultima))) else {})},
    )


_STATUS_ENVIO = {
    "pending": "aguardando liberação do envio", "handling": "em preparação pela loja", "ready_to_ship": "pronto para envio",
    "shipped": "em trânsito", "delivered": "entregue", "not_delivered": "não entregue", "cancelled": "cancelado",
}
_TTL_POS_VENDA_S = 10 * 60


def _data_br(iso) -> str:
    from datetime import datetime

    try:
        return datetime.fromisoformat(para_iso_utc(iso)).astimezone(FUSO_BRASILIA).strftime("%d/%m/%Y") if iso else ""
    except ValueError:
        return ""


def resumo_do_envio(envio: dict) -> dict:
    """Situacao do envio do Mercado Envios para o agente e a equipe: ultima_atualizacao, previsao."""
    status = str(envio.get("status") or "")
    previsao = _data_br(((envio.get("shipping_option") or {}).get("estimated_delivery_final") or {}).get("date")
                        or (envio.get("shipping_option") or {}).get("estimated_delivery_time", {}).get("date"))
    saida = {}
    if status:
        saida["ultima_atualizacao"] = "Envio " + _STATUS_ENVIO.get(status, status)
    if previsao and status not in ("delivered", "cancelled"):
        saida["previsao"] = previsao
    return saida


class ColetorML:
    def __init__(self, cliente, conta: str, agente_id: str = ""):
        self.cliente = cliente
        self.conta = conta
        self.agente_id = agente_id
        self._itens: dict[str, tuple[str, list[str], str]] = {}
        self._visual: dict[str, dict] = {}
        self._pos_venda: dict[str, tuple[float, dict]] = {}

    def _item(self, item_id: str) -> tuple[str, list[str], str]:
        """(titulo, ficha, descricao) do anuncio. Em caso de erro devolve vazio e tenta de novo na proxima vez."""
        if not item_id:
            return "", [], ""
        if item_id not in self._itens:
            try:
                item = self.cliente.obter_item(item_id)
            except Exception as exc:  # sem o anuncio ainda da pra responder, so com menos contexto
                logger.warning("[%s] Nao consegui o anuncio %s: %s", self.conta, item_id, exc)
                return "", [], ""
            try:
                descricao = re.sub(r"\s+", " ", str(self.cliente.obter_descricao(item_id) or "")).strip()[:MAX_DESCRICAO]
            except Exception as exc:  # a descricao e um extra
                logger.warning("[%s] Nao consegui a descricao de %s: %s", self.conta, item_id, exc)
                descricao = ""
            self._itens[item_id] = (str(item.get("title") or ""), ficha_do_item(item), descricao)
            self._visual[item_id] = foto_e_link(item)
        return self._itens[item_id]

    def _dados_do_pedido(self, resource: str) -> dict:
        """Produto (titulo, foto, link, ficha) e situacao do envio da compra da conversa pos-venda.
        Guardado por 10 min (a conversa nao lida volta a cada ciclo). Falhou: devolve o que deu."""
        guardado = self._pos_venda.get(resource)
        if guardado and time.monotonic() - guardado[0] < _TTL_POS_VENDA_S:
            return guardado[1]
        achado: dict = {}
        origem = re.search(r"/(packs|orders)/(\d+)", resource)
        if origem:
            try:
                numero, envio_id = origem.group(2), ""
                if origem.group(1) == "packs":
                    try:
                        pack = self.cliente.obter_pack(numero)
                    except Exception:  # compra de um pedido so: o numero do "pack" e o do proprio pedido
                        pack = None
                    if pack:
                        numero = str(((pack.get("orders") or [{}])[0]).get("id") or "")
                        envio_id = str((pack.get("shipment") or {}).get("id") or "")
                pedido = self.cliente.obter_pedido(numero) if numero else {}
                item_id = str((((pedido.get("order_items") or [{}])[0]).get("item") or {}).get("id") or "")
                envio_id = envio_id or str((pedido.get("shipping") or {}).get("id") or "")
                if item_id:
                    titulo, ficha, descricao = self._item(item_id)
                    achado.update({k: v for k, v in {"item_id": item_id, "produto": titulo, "ficha": ficha,
                                                      "descricao": descricao, **self._visual.get(item_id, {})}.items() if v})
                if envio_id:
                    entrega = resumo_do_envio(self.cliente.obter_envio(envio_id))
                    if entrega:
                        achado["entrega"] = entrega
            except Exception as exc:  # a compra e um extra: sem ela ainda da pra responder
                logger.warning("[%s] Nao consegui a compra de %s: %s", self.conta, resource, exc)
        self._pos_venda[resource] = (time.monotonic(), achado)
        return achado

    def coletar_perguntas(self) -> list[Entrada]:
        entradas = []
        for q in self.cliente.listar_perguntas_sem_resposta():
            texto = str(q.get("text") or "").strip()
            if not texto or q.get("id") is None:
                continue
            item_id = str(q.get("item_id") or "")
            contexto = {"historico": [], "cliente_enviou_foto": False}
            titulo, ficha, descricao = self._item(item_id)
            if item_id:
                contexto["item_id"] = item_id
            if titulo:
                contexto["produto"] = titulo
            if ficha:
                contexto["ficha"] = ficha
            if descricao:
                contexto["descricao"] = descricao
            contexto.update(self._visual.get(item_id, {}))
            if (recebida := para_iso_utc(q.get("date_created"))):
                contexto["recebida_em"] = recebida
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
                for chave, valor in self._dados_do_pedido(resource).items():
                    entrada.contexto.setdefault(chave, valor)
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
