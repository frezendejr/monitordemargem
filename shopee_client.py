"""Cliente da API da Shopee (Open Platform v2, OAuth2 + assinatura HMAC-SHA256).

Complementa o tiny_client.py: pros canais Shopee (shopee_1, shopee_2 - ver
config.yaml) onde a autorizacao abaixo for feita, o monitor podera consultar
a API da Shopee pra pegar comissao/frete/Ads REAIS do pedido, em vez de
estimar por % fixo (mesmo padrao ja usado pro Mercado Livre - ver
ml_client.py, DetalheFinanceiroPedido/obter_detalhe_financeiro_pedido).

Calibrado em 27/09/2026 contra pedido real (Shopee 1, COMPLETED) - ver
docstring de obter_detalhe_financeiro_pedido() pros nomes de campo
confirmados e a conta que bate exata com escrow_amount.

Fluxo de autorizacao (manual, uma vez por loja Shopee):
    python shopee_client.py --loja shopee_1 --auth-url
    # abrir a URL impressa (valida so 5 minutos!), logar como ADMIN da loja,
    # autorizar o app - a Shopee redireciona pra
    #   SHOPEE_REDIRECT_URI?code=XXXX&shop_id=NNNNN
    # (mesmo que a pagina de 404) - copiar os dois valores da URL
    python shopee_client.py --loja shopee_1 --exchange-code XXXX --shop-id NNNNN
    # salva o access_token/refresh_token em shopee_tokens_shopee_1.json

Depois disso, os metodos de leitura renovam o access_token sozinhos quando
necessario (access_token dura 4h, refresh_token dura 30 dias - prazos
documentados pela Shopee).

Comecar pelo ambiente de teste (--ambiente test, o padrao) contra a
"Test Account-Sandbox" do Shopee Open Platform Console antes de autorizar
lojas de producao de verdade.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from token_lock import trava_renovacao

logger = logging.getLogger(__name__)


@dataclass
class DetalheFinanceiroPedidoShopee:
    receita_liquida: float
    valor_venda: float
    comissao_real: float
    frete_real: float
    ads_real: float | None = None


BASE_URL_PROD = "https://partner.shopeemobile.com"
BASE_URL_TEST = "https://openplatform.sandbox.test-stable.shopee.sg"
# Confirmado direto no "API Test Tool" do Shopee Open Platform Console
# (2026-09-21) - documentacao publica de terceiros indicava
# "partner.test-stable.shopeemobile.com", que dava "Wrong sign" (era o
# dominio errado, nao um bug de assinatura).


class ShopeeApiError(RuntimeError):
    """Erro retornado pela API da Shopee (resposta com campo 'error' preenchido,
    ou HTTP nao-2xx)."""


def _base_url(ambiente: str) -> str:
    return BASE_URL_TEST if ambiente == "test" else BASE_URL_PROD


def _assinar(partner_key: str, base_string: str) -> str:
    return hmac.new(partner_key.encode("utf-8"), base_string.encode("utf-8"), hashlib.sha256).hexdigest()


def montar_url_autorizacao(partner_id: str, partner_key: str, redirect_uri: str, ambiente: str = "test") -> str:
    """URL que o ADMIN da loja Shopee abre pra autorizar o app - a Shopee
    redireciona de volta pra `redirect_uri` com ?code=...&shop_id=...
    (copiar os 2 valores, mesmo que a pagina de 404). Link valido por SO
    5 MINUTOS - gerar de novo se demorar."""
    path = "/api/v2/shop/auth_partner"
    timestamp = int(time.time())
    sign = _assinar(partner_key, f"{partner_id}{path}{timestamp}")
    return (
        f"{_base_url(ambiente)}{path}?partner_id={partner_id}&timestamp={timestamp}"
        f"&sign={sign}&redirect={redirect_uri}"
    )


def _tokens_path(loja: str) -> Path:
    return Path(f"shopee_tokens_{loja}.json")


def _modo_nuvem() -> bool:
    """Em ambiente sem disco persistente (GitHub Actions), os tokens tem
    que ir pro Supabase - senao o refresh_token se perde entre execucoes.
    Ativado via MARGIN_MONITOR_CLOUD=1 (mesma variavel do ml_client.py)."""
    return os.environ.get("MARGIN_MONITOR_CLOUD") == "1"


def _salvar_tokens(loja: str, dados: dict) -> None:
    dados = dict(dados)
    dados["obtido_em"] = time.time()
    if _modo_nuvem():
        _salvar_tokens_supabase(loja, dados)
    else:
        _tokens_path(loja).write_text(json.dumps(dados, indent=2), encoding="utf-8")


def _carregar_tokens(loja: str) -> dict | None:
    if _modo_nuvem():
        return _carregar_tokens_supabase(loja)
    path = _tokens_path(loja)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _salvar_tokens_supabase(loja: str, dados: dict) -> None:
    url = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    payload = {
        "loja": loja,
        "shop_id": str(dados["shop_id"]),
        "access_token": dados["access_token"],
        "refresh_token": dados["refresh_token"],
        "expire_in": dados.get("expire_in"),
        "obtido_em": dados["obtido_em"],
    }
    resp = requests.post(
        f"{url}/rest/v1/margin_monitor_shopee_tokens?on_conflict=loja",
        json=payload,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        },
        timeout=15,
    )
    resp.raise_for_status()


def _carregar_tokens_supabase(loja: str) -> dict | None:
    url = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_shopee_tokens",
        params={"loja": f"eq.{loja}", "select": "*"},
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        timeout=15,
    )
    resp.raise_for_status()
    linhas = resp.json()
    return linhas[0] if linhas else None


def trocar_code_por_token(
    loja: str, partner_id: str, partner_key: str, code: str, shop_id: str, ambiente: str = "test"
) -> dict:
    path = "/api/v2/auth/token/get"
    timestamp = int(time.time())
    sign = _assinar(partner_key, f"{partner_id}{path}{timestamp}")
    resp = requests.post(
        f"{_base_url(ambiente)}{path}",
        params={"partner_id": partner_id, "timestamp": timestamp, "sign": sign},
        json={"code": code, "shop_id": int(shop_id), "partner_id": int(partner_id)},
        timeout=30,
    )
    if not resp.ok:
        raise ShopeeApiError(f"Falha ao trocar code por token: {resp.status_code} {resp.text}")
    dados = resp.json()
    if dados.get("error"):
        raise ShopeeApiError(f"Falha ao trocar code por token: {dados}")
    dados["shop_id"] = shop_id
    _salvar_tokens(loja, dados)
    return dados


def _renovar_com_refresh_token(
    loja: str, partner_id: str, partner_key: str, refresh_token: str, shop_id: str, ambiente: str = "test"
) -> dict:
    path = "/api/v2/auth/access_token/get"
    timestamp = int(time.time())
    sign = _assinar(partner_key, f"{partner_id}{path}{timestamp}")
    resp = requests.post(
        f"{_base_url(ambiente)}{path}",
        params={"partner_id": partner_id, "timestamp": timestamp, "sign": sign},
        json={"refresh_token": refresh_token, "shop_id": int(shop_id), "partner_id": int(partner_id)},
        timeout=30,
    )
    if not resp.ok:
        raise ShopeeApiError(
            f"Falha ao renovar token da loja '{loja}' (refresh_token pode ter expirado - "
            f"repetir --auth-url/--exchange-code pra essa loja): {resp.status_code} {resp.text}"
        )
    dados = resp.json()
    if dados.get("error"):
        raise ShopeeApiError(f"Falha ao renovar token da loja '{loja}': {dados}")
    dados["shop_id"] = shop_id
    _salvar_tokens(loja, dados)
    return dados


def _env_partner_id(loja: str) -> str:
    return os.environ[f"SHOPEE_PARTNER_ID_{loja.upper()}"]


def _env_partner_key(loja: str) -> str:
    return os.environ[f"SHOPEE_PARTNER_KEY_{loja.upper()}"]


class ShopeeClient:
    def __init__(
        self,
        loja: str,
        ambiente: str = "test",
        partner_id: str | None = None,
        partner_key: str | None = None,
    ):
        """`loja` e a chave do canal em config.yaml (ex.: "shopee_1") - define
        o arquivo/linha de tokens. Cada loja Shopee tem seu PROPRIO app/partner_id
        no Open Platform Console (a Shopee so libera 1 app por conta de
        desenvolvedor) - vem do .env por padrao
        (SHOPEE_PARTNER_ID_{LOJA}/SHOPEE_PARTNER_KEY_{LOJA}, ex.:
        SHOPEE_PARTNER_ID_SHOPEE_1)."""
        self.loja = loja
        self.ambiente = ambiente
        self.partner_id = partner_id or _env_partner_id(loja)
        self.partner_key = partner_key or _env_partner_key(loja)

    def _tokens_validos(self) -> dict:
        tokens = _carregar_tokens(self.loja)
        if not tokens:
            raise ShopeeApiError(
                f"Nenhum token salvo pra loja '{self.loja}' - rodar --auth-url e --exchange-code primeiro"
            )
        # access_token dura 4h (documentado pela Shopee) - renova com 5min de folga.
        expira_em = tokens["obtido_em"] + tokens.get("expire_in", 4 * 3600) - 300
        if time.time() >= expira_em:
            # Trava entre processos (monitor x agente de atendimento): quem chega depois
            # relê os tokens e reaproveita os que o outro acabou de renovar.
            with trava_renovacao(f"shopee_{self.loja}"):
                tokens = _carregar_tokens(self.loja) or tokens
                if time.time() >= tokens["obtido_em"] + tokens.get("expire_in", 4 * 3600) - 300:
                    logger.info("[%s] Access token expirado/perto de expirar - renovando", self.loja)
                    tokens = _renovar_com_refresh_token(
                        self.loja, self.partner_id, self.partner_key, tokens["refresh_token"], tokens["shop_id"],
                        self.ambiente,
                    )
        return tokens

    def _get(self, path: str, params: dict | None = None) -> dict:
        tokens = self._tokens_validos()
        timestamp = int(time.time())
        base_string = f"{self.partner_id}{path}{timestamp}{tokens['access_token']}{tokens['shop_id']}"
        sign = _assinar(self.partner_key, base_string)
        query = {
            "partner_id": self.partner_id,
            "timestamp": timestamp,
            "sign": sign,
            "access_token": tokens["access_token"],
            "shop_id": tokens["shop_id"],
            **(params or {}),
        }
        resp = requests.get(f"{_base_url(self.ambiente)}{path}", params=query, timeout=30)
        if not resp.ok:
            raise ShopeeApiError(f"Falha em {path}: {resp.status_code} {resp.text}")
        dados = resp.json()
        if dados.get("error"):
            raise ShopeeApiError(f"Erro da API Shopee em {path}: {dados}")
        return dados

    def _post(self, path: str, corpo: dict, params: dict | None = None) -> dict:
        """POST assinado (mesma assinatura do _get; os parametros de
        autenticacao vao na query e o payload vai em JSON no corpo)."""
        tokens = self._tokens_validos()
        timestamp = int(time.time())
        base_string = f"{self.partner_id}{path}{timestamp}{tokens['access_token']}{tokens['shop_id']}"
        sign = _assinar(self.partner_key, base_string)
        query = {
            "partner_id": self.partner_id,
            "timestamp": timestamp,
            "sign": sign,
            "access_token": tokens["access_token"],
            "shop_id": tokens["shop_id"],
            **(params or {}),
        }
        resp = requests.post(f"{_base_url(self.ambiente)}{path}", params=query, json=corpo, timeout=30)
        if not resp.ok:
            raise ShopeeApiError(f"Falha em {path}: {resp.status_code} {resp.text}")
        dados = resp.json()
        if dados.get("error"):
            raise ShopeeApiError(f"Erro da API Shopee em {path}: {dados}")
        return dados

    # --- Atendimento (Seller Chat) ---------------------------------------
    # Nomes de campo seguem a documentacao do SellerChat v2; o comando de teste
    # de conexao do agente (so leitura) confere se batem com a conta real.

    def listar_conversas_nao_lidas(self, page_size: int = 25, tipo: str = "unread") -> list[dict]:
        """/api/v2/sellerchat/get_conversation_list com type=unread - so a
        primeira pagina (as mais recentes); o ciclo roda a cada minuto.
        `tipo="all"` (so o teste de conexao usa) lista tambem as ja lidas."""
        resp = self._get(
            "/api/v2/sellerchat/get_conversation_list",
            {"direction": "latest", "type": tipo, "page_size": page_size},
        )
        return (resp.get("response") or {}).get("conversations") or []

    def obter_mensagens_conversa(self, conversation_id: str, page_size: int = 20) -> list[dict]:
        """/api/v2/sellerchat/get_message - as ultimas `page_size` mensagens da
        conversa, da mais antiga pra mais nova."""
        resp = self._get(
            "/api/v2/sellerchat/get_message",
            {"conversation_id": conversation_id, "page_size": page_size},
        )
        mensagens = list((resp.get("response") or {}).get("messages") or [])
        mensagens.sort(key=lambda m: m.get("created_timestamp") or 0)
        return mensagens

    def enviar_mensagem(self, to_id: str | int, texto: str) -> dict:
        """/api/v2/sellerchat/send_message (texto) para o comprador `to_id`."""
        return self._post(
            "/api/v2/sellerchat/send_message",
            {"to_id": int(to_id), "message_type": "text", "content": {"text": texto}},
        )

    def marcar_conversa_lida(self, conversation_id: str, ultima_mensagem_id: str) -> dict:
        """/api/v2/sellerchat/read_conversation - marca como lida ate a mensagem."""
        return self._post(
            "/api/v2/sellerchat/read_conversation",
            {"conversation_id": int(conversation_id), "last_read_message_id": str(ultima_mensagem_id)},
        )

    def obter_lista_pedidos(
        self,
        time_from: int,
        time_to: int,
        cursor: str = "",
        time_range_field: str = "update_time",
        page_size: int = 100,
    ) -> dict:
        """/api/v2/order/get_order_list - lista resumida de pedidos (so
        order_sn + status) numa janela de tempo. Shopee limita a janela a
        no maximo 15 dias por chamada (documentado) - pra janelas maiores,
        chamar varias vezes deslizando time_from/time_to. Pagina via
        `cursor` (resposta traz mais_pagina/next_cursor - nome de campo
        exato AINDA NAO confirmado, ver --debug-lista).

        `time_range_field`: "create_time" (pra backfill/historico) ou
        "update_time" (pra sync incremental - equivalente ao
        buscar_pedidos_atualizados_desde do tiny_client.py)."""
        return self._get(
            "/api/v2/order/get_order_list",
            {
                "time_range_field": time_range_field,
                "time_from": time_from,
                "time_to": time_to,
                "page_size": page_size,
                "cursor": cursor,
                "response_optional_fields": "order_status",
            },
        )

    def obter_detalhe_pedido(self, order_sn: str) -> dict:
        """/api/v2/order/get_order_detail - dados gerais do pedido (itens,
        valores, status). NAO tem o detalhamento de taxas/comissao - isso
        so vem em obter_escrow_detalhe."""
        return self._get(
            "/api/v2/order/get_order_detail",
            {
                "order_sn_list": order_sn,
                "response_optional_fields": "order_status,total_amount,item_list,actual_shipping_fee",
            },
        )

    def obter_pedidos_detalhados(self, order_sns: list[str]) -> list[dict]:
        """/api/v2/order/get_order_detail de ate 50 pedidos: comprador, status, itens e data de criacao."""
        resp = self._get(
            "/api/v2/order/get_order_detail",
            {"order_sn_list": ",".join(order_sns[:50]),
             "response_optional_fields": "buyer_user_id,order_status,item_list,create_time"},
        )
        return (resp.get("response") or {}).get("order_list") or []

    def obter_anuncio_basico(self, item_id: str | int) -> dict:
        """/api/v2/product/get_item_base_info de UM anuncio (nome, imagens). {} se a Shopee nao devolver."""
        resp = self._get("/api/v2/product/get_item_base_info", {"item_id_list": str(item_id)})
        return ((resp.get("response") or {}).get("item_list") or [{}])[0]

    def obter_escrow_detalhe(self, order_sn: str) -> dict:
        """/api/v2/payment/get_escrow_detail - onde ficam comissao/taxas
        reais cobradas pela Shopee nesse pedido (campo order_income). Nomes
        de campo confirmados em 27/09/2026 - ver obter_detalhe_financeiro_pedido."""
        return self._get("/api/v2/payment/get_escrow_detail", {"order_sn": order_sn})

    def obter_campanhas_com_metricas(self, dias: int = 7) -> list[dict]:
        """Combina get_product_level_campaign_id_list (lista de campanhas)
        + get_product_campaign_daily_performance (metricas diarias, somadas
        aqui pro periodo) - confirmado real em 27/09/2026. Diferente do
        Mercado Livre, a Shopee nao devolve o total do periodo pronto, so
        dia a dia (por isso soma manual). campaign_id_list aceita no maximo
        100 por chamada (documentado) - pagina em lotes.

        Retorna 1 dict por campanha: {campaign_id, gasto, faturamento
        (broad_gmv), roas (broad_roi), tacos (gasto/faturamento em %)}."""
        lista = self._get("/api/v2/ads/get_product_level_campaign_id_list", {"ad_type": "all"})
        campanha_ids = [str(c["campaign_id"]) for c in (lista.get("response", {}).get("campaign_list") or [])]
        if not campanha_ids:
            return []

        fim = datetime.now(timezone.utc).date()
        inicio = fim - timedelta(days=dias)
        resultado: list[dict] = []
        for i in range(0, len(campanha_ids), 100):
            lote = campanha_ids[i : i + 100]
            resp = self._get(
                "/api/v2/ads/get_product_campaign_daily_performance",
                {
                    "start_date": inicio.strftime("%d-%m-%Y"),
                    "end_date": fim.strftime("%d-%m-%Y"),
                    "campaign_id_list": ",".join(lote),
                },
            )
            for campanha in resp.get("response", {}).get("campaign_list") or []:
                dias_metricas = campanha.get("metrics_list") or []
                gasto = sum(float(d.get("expense") or 0) for d in dias_metricas)
                faturamento = sum(float(d.get("broad_gmv") or 0) for d in dias_metricas)
                resultado.append(
                    {
                        "campaign_id": campanha.get("campaign_id"),
                        "ad_name": campanha.get("ad_name"),
                        "gasto": gasto,
                        "faturamento": faturamento,
                        "tacos": round(gasto / faturamento * 100, 2) if faturamento else 0.0,
                        "roas": round(faturamento / gasto, 2) if gasto else 0.0,
                    }
                )
        return resultado

    def obter_anuncios_por_status(self, item_status: str = "UNLIST") -> list[dict]:
        """Todos os anuncios da loja num status - "UNLIST" e o "deslistado"
        (pausado) do Seller Center. /api/v2/product/get_item_list pagina por
        offset (page_size max 100) e so devolve item_id/status; o detalhe
        (nome, SKU, preco, estoque) vem de get_item_base_info, max 50 ids
        por chamada."""
        ids: list[int] = []
        offset = 0
        while True:
            resp = self._get(
                "/api/v2/product/get_item_list",
                {"offset": offset, "page_size": 100, "item_status": item_status},
            )
            corpo = resp.get("response") or {}
            ids.extend(int(i["item_id"]) for i in (corpo.get("item") or []))
            if not corpo.get("has_next_page"):
                break
            offset = corpo.get("next_offset") or offset + 100

        ids = list(dict.fromkeys(ids))
        anuncios: list[dict] = []
        for i in range(0, len(ids), 50):
            lote = ids[i : i + 50]
            resp = self._get(
                "/api/v2/product/get_item_base_info",
                {"item_id_list": ",".join(str(x) for x in lote)},
            )
            anuncios.extend((resp.get("response") or {}).get("item_list") or [])
        return anuncios

    def obter_detalhe_financeiro_pedido(self, order_sn: str) -> DetalheFinanceiroPedidoShopee:
        """Calibrado em 27/09/2026 contra pedido real da Shopee 1 (COMPLETED,
        260913UCJ09P0K) - ver get_escrow_detail.response.order_income:
          - escrow_amount: valor liquido que CAI NA CONTA do vendedor - ja vem
            com commission_fee, service_fee (inclui taxa de Ads/tecnica) e
            taxa de protecao de frete todos descontados pela propria Shopee
            (diferente do Mercado Livre, aqui NAO precisa recalcular ads por
            fora - conferido matematicamente: 27.99 - 5.04 - 5.54 - 0.49 -
            0.56 = 16.36 = escrow_amount exato).
          - order_selling_price: valor de venda bruto (o que o comprador
            pagaria sem desconto pago pela Shopee, equivalente ao
            "valor_venda" usado no Ads% do Mercado Livre).
          - commission_fee: comissao da Shopee.
          - actual_shipping_fee: custo real do frete (mesmo quando o
            comprador paga R$0 - a Shopee subsidia via shopee_shipping_rebate,
            que ja esta refletido dentro do escrow_amount)."""
        resp = self.obter_escrow_detalhe(order_sn)
        income = resp["response"]["order_income"]
        return DetalheFinanceiroPedidoShopee(
            receita_liquida=float(income["escrow_amount"]),
            valor_venda=float(income["order_selling_price"]),
            comissao_real=float(income["commission_fee"]),
            frete_real=float(income["actual_shipping_fee"]),
        )


def _main():
    load_dotenv()
    logging.basicConfig(level=logging.INFO)

    parser = argparse.ArgumentParser(description="Depuracao do cliente Shopee")
    parser.add_argument("--loja", required=True, metavar="CHAVE", help="Chave do canal Shopee, ex.: shopee_1")
    parser.add_argument("--ambiente", default="test", choices=["test", "prod"], help="Sandbox (test, padrao) ou producao")
    parser.add_argument("--auth-url", action="store_true", help="Imprime a URL de autorizacao (valida 5 min)")
    parser.add_argument("--exchange-code", metavar="CODE", help="Troca o code por access_token/refresh_token")
    parser.add_argument("--shop-id", metavar="SHOP_ID", help="shop_id que veio junto com o code na redirect_uri")
    parser.add_argument("--debug-pedido", metavar="ORDER_SN", help="Imprime o JSON completo de um pedido")
    parser.add_argument("--debug-escrow", metavar="ORDER_SN", help="Imprime o detalhe financeiro (escrow) de um pedido")
    parser.add_argument(
        "--debug-lista", metavar="DIAS", type=int, help="Imprime pedidos atualizados nos ultimos N dias (max 15)"
    )
    args = parser.parse_args()

    redirect_uri = os.environ["SHOPEE_REDIRECT_URI"]

    if args.auth_url:
        print(montar_url_autorizacao(_env_partner_id(args.loja), _env_partner_key(args.loja), redirect_uri, args.ambiente))
    elif args.exchange_code:
        if not args.shop_id:
            raise SystemExit("--shop-id e obrigatorio junto com --exchange-code (veio na URL de redirect)")
        tokens = trocar_code_por_token(
            args.loja, _env_partner_id(args.loja), _env_partner_key(args.loja), args.exchange_code, args.shop_id, args.ambiente
        )
        print(f"Tokens salvos em {_tokens_path(args.loja)}")
        print(json.dumps({k: v for k, v in tokens.items() if k not in ("access_token", "refresh_token")}, indent=2))
    elif args.debug_pedido:
        cliente = ShopeeClient(args.loja, args.ambiente)
        pedido = cliente.obter_detalhe_pedido(args.debug_pedido)
        print(json.dumps(pedido, indent=2, ensure_ascii=False))
    elif args.debug_escrow:
        cliente = ShopeeClient(args.loja, args.ambiente)
        escrow = cliente.obter_escrow_detalhe(args.debug_escrow)
        print(json.dumps(escrow, indent=2, ensure_ascii=False))
    elif args.debug_lista:
        cliente = ShopeeClient(args.loja, args.ambiente)
        agora = int(time.time())
        lista = cliente.obter_lista_pedidos(agora - args.debug_lista * 86400, agora)
        print(json.dumps(lista, indent=2, ensure_ascii=False))
    else:
        parser.print_help()


if __name__ == "__main__":
    _main()
