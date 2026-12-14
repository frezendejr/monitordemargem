"""Cliente da API do Mercado Livre (OAuth2 + receita liquida exata por pedido).

Complementa o tiny_client.py: pros canais de Mercado Livre onde ja fizemos a
autorizacao OAuth (hoje so Meli Conta 2 - ver config.yaml, campo
`ml_tokens_path` de cada canal meli_*), o monitor consulta a API do ML +
Mercado Pago pra pegar a receita liquida EXATA do pedido
(transaction_details.net_received_amount), em vez de estimar comissao/frete
por %. Confirmado contra o extrato real de um pedido (ver README).

Uma unica aplicacao (ML_APP_ID/ML_CLIENT_SECRET) e reaproveitada pras 4
contas Meli - so o fluxo de autorizacao (passos 1-3 abaixo) precisa ser
repetido uma vez por conta, gerando um arquivo de tokens proprio pra cada uma.

Fluxo de autorizacao (manual, uma vez por conta Meli):
    python ml_client.py --conta meli_conta_2 --auth-url
    # abrir a URL impressa, logar como ADMIN da conta Meli em questao, autorizar
    # copiar o "code" da URL de redirect (mesmo que ela de 404)
    python ml_client.py --conta meli_conta_2 --exchange-code SEU_CODE
    # salva o access_token/refresh_token em ml_tokens_meli_conta_2.json

Depois disso, os metodos de leitura renovam o access_token sozinhos quando
necessario (usam e persistem o refresh_token, que e de uso unico).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from token_lock import trava_renovacao

logger = logging.getLogger(__name__)


@dataclass
class DetalheFinanceiroPedido:
    receita_liquida: float
    valor_venda: float
    comissao_real: float
    frete_real: float
    anuncios: dict[str, str] = None  # seller_sku -> id do anuncio (ex.: "MLB2048260121")

BASE_URL = "https://api.mercadolibre.com"
MP_BASE_URL = "https://api.mercadopago.com"
AUTH_URL = "https://auth.mercadolivre.com.br/authorization"

# Chamadas simultaneas de /items/{id} em obter_anuncios_por_status - poucas,
# pra nao estourar o limite de requisicoes do app (429).
_THREADS_DETALHE_ITEM = 5


class MLApiError(RuntimeError):
    """Erro retornado pela API do Mercado Livre/Mercado Pago."""


def montar_url_autorizacao(app_id: str, redirect_uri: str) -> str:
    return f"{AUTH_URL}?response_type=code&client_id={app_id}&redirect_uri={redirect_uri}"


def _tokens_path(conta: str) -> Path:
    return Path(f"ml_tokens_{conta}.json")


def _modo_nuvem() -> bool:
    """Em ambiente sem disco persistente (GitHub Actions), os tokens tem
    que ir pro Supabase - senao o refresh_token (uso unico) se perde entre
    execucoes e a autorizacao inteira quebra depois de 1 rodada. Ativado
    via MARGIN_MONITOR_CLOUD=1 (setado no workflow do GitHub Actions)."""
    return os.environ.get("MARGIN_MONITOR_CLOUD") == "1"


def _salvar_tokens(conta: str, dados: dict) -> None:
    dados = dict(dados)
    dados["obtido_em"] = time.time()
    if _modo_nuvem():
        _salvar_tokens_supabase(conta, dados)
    else:
        _tokens_path(conta).write_text(json.dumps(dados, indent=2), encoding="utf-8")


def _carregar_tokens(conta: str) -> dict | None:
    if _modo_nuvem():
        return _carregar_tokens_supabase(conta)
    path = _tokens_path(conta)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _salvar_tokens_supabase(conta: str, dados: dict) -> None:
    url = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    payload = {
        "conta": conta,
        "access_token": dados["access_token"],
        "refresh_token": dados["refresh_token"],
        "expires_in": dados["expires_in"],
        "obtido_em": dados["obtido_em"],
    }
    resp = requests.post(
        f"{url}/rest/v1/margin_monitor_ml_tokens?on_conflict=conta",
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


def _carregar_tokens_supabase(conta: str) -> dict | None:
    url = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_ml_tokens",
        params={"conta": f"eq.{conta}", "select": "*"},
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        timeout=15,
    )
    resp.raise_for_status()
    linhas = resp.json()
    return linhas[0] if linhas else None


def trocar_code_por_token(conta: str, app_id: str, client_secret: str, code: str, redirect_uri: str) -> dict:
    resp = requests.post(
        f"{BASE_URL}/oauth/token",
        headers={"accept": "application/json", "content-type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "authorization_code",
            "client_id": app_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        },
        timeout=30,
    )
    if not resp.ok:
        raise MLApiError(f"Falha ao trocar code por token: {resp.status_code} {resp.text}")

    tokens = resp.json()
    _salvar_tokens(conta, tokens)
    return tokens


def _renovar_com_refresh_token(conta: str, app_id: str, client_secret: str, refresh_token: str) -> dict:
    resp = requests.post(
        f"{BASE_URL}/oauth/token",
        headers={"accept": "application/json", "content-type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "refresh_token",
            "client_id": app_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        },
        timeout=30,
    )
    if not resp.ok:
        raise MLApiError(
            f"Falha ao renovar token de '{conta}' (refresh_token pode ter expirado - "
            f"repetir --auth-url/--exchange-code pra essa conta): {resp.status_code} {resp.text}"
        )

    tokens = resp.json()
    _salvar_tokens(conta, tokens)
    return tokens


def _env_app_id(conta: str) -> str:
    return os.environ[f"ML_APP_ID_{conta.upper()}"]


def _env_client_secret(conta: str) -> str:
    return os.environ[f"ML_CLIENT_SECRET_{conta.upper()}"]


class MLClient:
    def __init__(self, conta: str, app_id: str | None = None, client_secret: str | None = None):
        """`conta` e a chave do canal em config.yaml (ex.: "meli_conta_2") -
        define tanto o arquivo de tokens quanto o app OAuth usado (cada
        conta Meli tem seu proprio app/Client ID/Client Secret, ver .env)."""
        self.conta = conta
        self.app_id = app_id or _env_app_id(conta)
        self.client_secret = client_secret or _env_client_secret(conta)

    def _access_token_valido(self) -> str:
        tokens = _carregar_tokens(self.conta)
        if not tokens:
            raise MLApiError(
                f"Nenhum token salvo pra '{self.conta}' - rodar --auth-url e --exchange-code primeiro"
            )

        # access_token expira em expires_in segundos (6h) a partir de obtido_em.
        # Renova com uma margem de seguranca de 5 minutos.
        expira_em = tokens["obtido_em"] + tokens["expires_in"] - 300
        if time.time() >= expira_em:
            # O refresh_token e de uso unico: com a trava, o monitor e o agente de
            # atendimento nao renovam ao mesmo tempo (quem chega depois reutiliza o novo).
            with trava_renovacao(f"ml_{self.conta}"):
                tokens = _carregar_tokens(self.conta) or tokens
                if time.time() >= tokens["obtido_em"] + tokens["expires_in"] - 300:
                    logger.info("[%s] Access token expirado/perto de expirar - renovando", self.conta)
                    tokens = _renovar_com_refresh_token(
                        self.conta, self.app_id, self.client_secret, tokens["refresh_token"]
                    )

        return tokens["access_token"]

    # --- Atendimento: perguntas e mensagens pos-venda ---------------------

    def _requisitar(self, metodo: str, caminho: str, **kw) -> dict:
        """Chamada autenticada generica (usada pelo atendimento). Erro HTTP vira MLApiError."""
        resp = requests.request(
            metodo,
            f"{BASE_URL}{caminho}",
            headers={"Authorization": f"Bearer {self._access_token_valido()}"},
            timeout=30,
            **kw,
        )
        if not resp.ok:
            raise MLApiError(f"{metodo} {caminho} falhou: {resp.status_code} {resp.text}")
        return resp.json() if resp.content else {}

    def obter_reputacao(self) -> dict:
        """GET /users/{id}: o campo seller_reputation traz a cor (level_id) e as taxas dos ultimos 60 dias."""
        return self._requisitar("GET", f"/users/{self.obter_seller_id()}")

    def obter_seller_id(self) -> int:
        """ID do vendedor desta conta (/users/me), guardado em memoria."""
        if getattr(self, "_seller_id", None) is None:
            self._seller_id = int(self._requisitar("GET", "/users/me")["id"])
        return self._seller_id

    def listar_perguntas_sem_resposta(self, limite: int = 50) -> list[dict]:
        """/questions/search?status=UNANSWERED - perguntas publicas ainda sem resposta (mais antigas primeiro)."""
        corpo = self._requisitar(
            "GET",
            "/questions/search",
            params={
                "seller_id": self.obter_seller_id(),
                "status": "UNANSWERED",
                "api_version": 4,
                "sort_fields": "date_created",
                "sort_types": "ASC",
                "limit": limite,
            },
        )
        return corpo.get("questions") or []

    def responder_pergunta(self, question_id: str | int, texto: str) -> dict:
        """POST /answers - responde a pergunta publica."""
        return self._requisitar("POST", "/answers", json={"question_id": int(question_id), "text": texto})

    def listar_mensagens_nao_lidas(self) -> list[dict]:
        """/messages/unread (pos-venda, como vendedor): [{"resource": "/packs/.../sellers/...", "count": n}]."""
        corpo = self._requisitar("GET", "/messages/unread", params={"role": "seller", "tag": "post_sale"})
        return corpo.get("results") or []

    def obter_mensagens(self, resource: str, marcar_lida: bool = False) -> dict:
        """GET /messages{resource}. Por padrao NAO marca como lida (mark_as_read=false):
        se o robo cair antes de gravar, a mensagem continua na lista de nao lidas."""
        return self._requisitar(
            "GET",
            f"/messages{resource}",
            params={"tag": "post_sale", "mark_as_read": "true" if marcar_lida else "false"},
        )

    def enviar_mensagem(self, caminho: str, destinatario_id: str | int, texto: str) -> dict:
        """POST /messages{caminho}?tag=post_sale - envia a mensagem ao `destinatario_id`."""
        return self._requisitar(
            "POST",
            f"/messages{caminho}",
            params={"tag": "post_sale"},
            json={
                "from": {"user_id": str(self.obter_seller_id())},
                "to": {"user_id": str(destinatario_id)},
                "text": texto,
            },
        )

    def obter_pedido(self, order_id: str) -> dict:
        access_token = self._access_token_valido()
        resp = requests.get(
            f"{BASE_URL}/orders/{order_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
        )
        if not resp.ok:
            raise MLApiError(f"Falha ao obter pedido {order_id}: {resp.status_code} {resp.text}")
        return resp.json()

    def buscar_pedidos_pagos_atualizados(self, desde: datetime, ate: datetime) -> list[dict]:
        """/orders/search do vendedor dessa conta - pedidos PAGOS cujo
        date_last_updated cai em [desde, ate] (equivalente ao
        buscar_pedidos_atualizados_desde do Tiny). Devolve os pedidos
        completos (order_items, payments, pack_id, date_created...), ja
        ordenados do mais antigo pro mais novo. Datas em UTC (aware)."""
        access_token = self._access_token_valido()
        headers = {"Authorization": f"Bearer {access_token}"}
        resp = requests.get(f"{BASE_URL}/users/me", headers=headers, timeout=15)
        if not resp.ok:
            raise MLApiError(f"Falha ao obter seller_id de '{self.conta}': {resp.status_code} {resp.text}")
        seller_id = resp.json()["id"]

        fmt = "%Y-%m-%dT%H:%M:%S.000-00:00"
        pedidos: list[dict] = []
        offset = 0
        while True:
            resp = requests.get(
                f"{BASE_URL}/orders/search",
                headers=headers,
                params={
                    "seller": seller_id,
                    "order.status": "paid",
                    "order.date_last_updated.from": desde.astimezone(timezone.utc).strftime(fmt),
                    "order.date_last_updated.to": ate.astimezone(timezone.utc).strftime(fmt),
                    "sort": "date_asc",
                    "limit": 50,
                    "offset": offset,
                },
                timeout=30,
            )
            if not resp.ok:
                raise MLApiError(f"Falha ao buscar pedidos de '{self.conta}': {resp.status_code} {resp.text}")
            corpo = resp.json()
            pedidos.extend(corpo.get("results") or [])
            offset += 50
            if offset >= (corpo.get("paging") or {}).get("total", 0):
                break
        return pedidos

    def obter_pagamento(self, payment_id: str) -> dict:
        """Detalhe do pagamento via Mercado Pago (mesmo token do ML no
        Brasil) - onde a tarifa e o estorno exatos aparecem
        (transaction_details.net_received_amount)."""
        access_token = self._access_token_valido()
        resp = requests.get(
            f"{MP_BASE_URL}/v1/payments/{payment_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
        )
        if not resp.ok:
            raise MLApiError(f"Falha ao obter pagamento {payment_id}: {resp.status_code} {resp.text}")
        return resp.json()

    def obter_pack(self, pack_id: str) -> dict:
        """Um "pack" agrupa varios `orders` do ML que saem no mesmo envio
        (compra combinada) - a Tiny as vezes guarda o pack_id em
        numero_ecommerce em vez do order_id de verdade, e /orders/{id} da
        404 pra esse numero (confirmado: pack 2000015106907205 continha o
        order real 2000018537732164, total R$59,99 - batia exato com o
        total_pedido ja gravado)."""
        access_token = self._access_token_valido()
        resp = requests.get(
            f"{BASE_URL}/packs/{pack_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
        )
        if not resp.ok:
            raise MLApiError(f"Falha ao obter pack {pack_id}: {resp.status_code} {resp.text}")
        return resp.json()

    def obter_envio(self, shipping_id: str) -> dict:
        """Detalhe do envio (Mercado Envios) - onde o frete REAL cobrado do
        vendedor aparece em shipping_option.list_cost (confirmado contra o
        pedido real 2000018537926936: list_cost=27.05, extrato mostrava
        "Envios: -R$27,05" - o campo `cost` e o que o COMPRADOR pagou, quase
        sempre 0 em frete gratis, nao serve pra isso)."""
        access_token = self._access_token_valido()
        resp = requests.get(
            f"{BASE_URL}/shipments/{shipping_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
        )
        if not resp.ok:
            raise MLApiError(f"Falha ao obter envio {shipping_id}: {resp.status_code} {resp.text}")
        return resp.json()

    def obter_descricao(self, item_id: str) -> str:
        """Texto da descricao do anuncio (GET /items/{id}/description, plain_text). E onde o vendedor costuma
        escrever material, cuidados e detalhes que nao estao nos atributos."""
        access_token = self._access_token_valido()
        resp = requests.get(
            f"{BASE_URL}/items/{item_id}/description",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
        if resp.status_code == 404:
            return ""  # anuncio sem descricao
        if not resp.ok:
            raise MLApiError(f"Falha ao obter descricao de {item_id}: {resp.status_code} {resp.text}")
        return str(resp.json().get("plain_text") or "")

    def obter_item(self, item_id: str) -> dict:
        """Detalhe COMPLETO do anuncio (MLB...) - category_id, status,
        available_quantity (estoque total) e variations[] (estoque por
        variacao/tamanho/cor, campo attribute_combinations). Precisa de
        token (o endpoint bloqueia acesso anonimo com 403
        "PA_UNAUTHORIZED_RESULT_FROM_POLICIES", confirmado real em
        2026-09-19), e precisa ser o token da MESMA subconta dona do
        anuncio - usar token de outra subconta Meli tambem da 403."""
        access_token = self._access_token_valido()
        resp = requests.get(
            f"{BASE_URL}/items/{item_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
        if not resp.ok:
            raise MLApiError(f"Falha ao obter item {item_id}: {resp.status_code} {resp.text}")
        return resp.json()

    def obter_advertiser_id(self) -> int | None:
        """/advertising/advertisers?product_id=PADS - o advertiser_id do
        Mercado Ads (Product Ads) dessa subconta, necessario pras chamadas
        de obter_itens_com_ads. Retorna None se a conta nao tiver Mercado
        Ads habilitado (lista vazia)."""
        access_token = self._access_token_valido()
        resp = requests.get(
            f"{BASE_URL}/advertising/advertisers",
            headers={"Authorization": f"Bearer {access_token}", "Api-Version": "1"},
            params={"product_id": "PADS"},
            timeout=15,
        )
        if not resp.ok:
            raise MLApiError(f"Falha ao obter advertiser_id: {resp.status_code} {resp.text}")
        advertisers = resp.json().get("advertisers") or []
        return advertisers[0]["advertiser_id"] if advertisers else None

    def obter_itens_com_ads(self, item_ids: list[str], advertiser_id: int) -> set[str]:
        """/advertising/MLB/advertisers/{id}/product_ads/items?item_ids=...
        (confirmado real em 2026-09-21, nao documentado publicamente do
        jeito certo - parametro e "item_ids" no plural, aceita lote
        separado por virgula, MAXIMO 50 POR CHAMADA - "Maximum of 50
        item_ids allowed", confirmado real - pagina em lotes de 50) -
        devolve so os item_id que TEM anuncio de Product Ads ativo (item
        sem Ads simplesmente nao aparece no resultado, sem erro). Usado
        pro alerta de "grade furada com ADS ativo" - so dispara pra quem
        esta gastando com anuncio pago."""
        if not item_ids:
            return set()
        access_token = self._access_token_valido()
        encontrados: set[str] = set()
        for i in range(0, len(item_ids), 50):
            lote = item_ids[i : i + 50]
            resp = requests.get(
                f"{BASE_URL}/advertising/MLB/advertisers/{advertiser_id}/product_ads/items",
                headers={"Authorization": f"Bearer {access_token}", "Api-Version": "1"},
                params={"item_ids": ",".join(lote)},
                timeout=15,
            )
            if not resp.ok:
                raise MLApiError(f"Falha ao checar Ads dos itens: {resp.status_code} {resp.text}")
            resultados = resp.json().get("results") or []
            encontrados.update(r["item_id"] for r in resultados)
        return encontrados

    def obter_campanhas_com_metricas(self, advertiser_id: int, dias: int = 7) -> list[dict]:
        """/advertising/MLB/advertisers/{id}/product_ads/campaigns/search
        com date_from/date_to/metrics - confirmado real em 27/09/2026 (o
        endpoint sem esses parametros so devolve metadado da campanha, sem
        metricas - precisa passar os 3 juntos). Cada resultado vem com um
        campo "metrics" contendo cost/total_amount/acos/roas/units_quantity
        ja calculados pela API pro periodo pedido - nao precisa somar dia a
        dia como a Shopee. acos = TACOS (gasto/faturamento, em %)."""
        access_token = self._access_token_valido()
        fim = date.today()
        inicio = fim - timedelta(days=dias)
        campanhas: list[dict] = []
        offset = 0
        while True:
            resp = requests.get(
                f"{BASE_URL}/advertising/MLB/advertisers/{advertiser_id}/product_ads/campaigns/search",
                headers={"Authorization": f"Bearer {access_token}", "Api-Version": "1"},
                params={
                    "date_from": inicio.isoformat(),
                    "date_to": fim.isoformat(),
                    "metrics": "clicks,prints,cost,acos,roas,total_amount,units_quantity",
                    "limit": 50,
                    "offset": offset,
                },
                timeout=15,
            )
            if not resp.ok:
                raise MLApiError(f"Falha ao buscar campanhas com metricas: {resp.status_code} {resp.text}")
            corpo = resp.json()
            campanhas.extend(corpo.get("results") or [])
            paging = corpo.get("paging") or {}
            offset += paging.get("limit", 50)
            if offset >= paging.get("total", 0):
                break
        return campanhas

    def obter_anuncios_por_status(self, status: str = "paused") -> list[dict]:
        """Todos os anuncios da conta num status (padrao: "paused").

        /users/{seller_id}/items/search?status=... com search_type=scan (o
        modo por offset trava em 1000 resultados; o scan pagina por
        scroll_id sem teto) + /items/{id} de cada anuncio pra trazer
        titulo/preco/estoque/sub_status.

        O multiget /items?ids= NAO serve mais: o ML responde 403
        "ResourceDeprecated - client no longer allowed to consume this
        resource" pros apps destas contas (confirmado real em 16/11/2026,
        nas 4 contas Meli). Por isso 1 chamada por anuncio, em paralelo com
        poucas threads e retry em 429/5xx (ver _obter_item_com_retry).
        Falha pontual num anuncio so tira ele da lista (com aviso no log);
        se metade ou mais falhar, a conta inteira falha."""
        access_token = self._access_token_valido()
        headers = {"Authorization": f"Bearer {access_token}"}
        resp = requests.get(f"{BASE_URL}/users/me", headers=headers, timeout=15)
        if not resp.ok:
            raise MLApiError(f"Falha ao obter seller_id de '{self.conta}': {resp.status_code} {resp.text}")
        seller_id = resp.json()["id"]

        ids: list[str] = []
        scroll_id: str | None = None
        while True:
            params = {"status": status, "search_type": "scan", "limit": 100}
            if scroll_id:
                params["scroll_id"] = scroll_id
            resp = requests.get(f"{BASE_URL}/users/{seller_id}/items/search", headers=headers, params=params, timeout=30)
            if not resp.ok:
                raise MLApiError(f"Falha ao listar anuncios '{status}' de '{self.conta}': {resp.status_code} {resp.text}")
            corpo = resp.json()
            resultados = corpo.get("results") or []
            if not resultados:
                break
            ids.extend(resultados)
            scroll_id = corpo.get("scroll_id")
            if not scroll_id:
                break

        ids = list(dict.fromkeys(ids))

        def detalhe(item_id: str) -> dict | MLApiError | None:
            try:
                return self._obter_item_com_retry(item_id, headers)
            except MLApiError as erro:
                return erro

        with ThreadPoolExecutor(max_workers=_THREADS_DETALHE_ITEM) as pool:
            detalhes = list(pool.map(detalhe, ids))
        erros = [d for d in detalhes if isinstance(d, MLApiError)]
        if erros and len(erros) * 2 >= len(ids):
            # Metade ou mais falhou: e problema de token/permissao/limite da
            # conta, nao de um anuncio especifico - sobe o erro pro job manter
            # o snapshot anterior em vez de gravar uma lista quase vazia.
            raise erros[0]
        for erro in erros:
            logger.warning("[%s] Anuncio ignorado na lista de pausados: %s", self.conta, erro)
        return [d for d in detalhes if isinstance(d, dict)]

    def _obter_item_com_retry(self, item_id: str, headers: dict, tentativas: int = 4) -> dict | None:
        """GET /items/{id} com retry (espera 1s, 2s, 4s) em 429, 5xx e erro
        de rede. Anuncio que sumiu entre a busca e o detalhe (404) volta
        None. Outro erro da API sobe como MLApiError (erro de rede depois
        das tentativas sobe como requests.RequestException)."""
        resp = None
        for tentativa in range(tentativas):
            if tentativa:
                time.sleep(2 ** (tentativa - 1))
            try:
                resp = requests.get(f"{BASE_URL}/items/{item_id}", headers=headers, timeout=30)
            except requests.RequestException:
                if tentativa == tentativas - 1:
                    raise
                continue
            if resp.ok:
                return resp.json()
            if resp.status_code == 404:
                return None
            if resp.status_code != 429 and resp.status_code < 500:
                break
        raise MLApiError(f"Falha ao obter anuncio {item_id} de '{self.conta}': {resp.status_code} {resp.text}")

    def obter_categoria(self, category_id: str) -> dict:
        """Detalhe da categoria (nome + path_from_root, a hierarquia
        completa) - endpoint publico do Meli, nao precisa de token."""
        resp = requests.get(f"{BASE_URL}/categories/{category_id}", timeout=15)
        if not resp.ok:
            raise MLApiError(f"Falha ao obter categoria {category_id}: {resp.status_code} {resp.text}")
        return resp.json()

    def obter_receita_liquida_pedido(self, ml_order_id: str) -> float:
        """Soma o net_received_amount de todos os pagamentos aprovados do
        pedido - o valor que a Amo efetivamente recebe, ja liquido de
        tarifa/frete real e de qualquer cupom subsidiado pelo ML."""
        return self.obter_detalhe_financeiro_pedido(ml_order_id).receita_liquida

    def obter_detalhe_financeiro_pedido(self, ml_order_id: str) -> "DetalheFinanceiroPedido":
        """Detalhe financeiro exato do pedido (nao estimado por %):

        - valor_venda: soma de unit_price*quantity dos itens (preco de
          tabela, o que aparece como "Preco do produto" no extrato do ML).
        - comissao_real: soma de order_items[].sale_fee - confirmado que bate
          exatamente com "Tarifa de venda total" do extrato (pedido real
          2000018537926936: sale_fee=47.50, extrato mostrava -R$47,50).
        - receita_liquida: soma do net_received_amount dos pagamentos
          aprovados - o que a Amo recebe de fato.
        - frete_real: shipping_option.list_cost do envio (endpoint
          /shipments/{id}, via `shipping.id` do pedido) - confirmado que
          bate exatamente com "Envios" do extrato (pedido real
          2000018537926936: list_cost=27.05, extrato mostrava -R$27,05). Se
          o pedido nao tiver envio (retirada em loja, etc.) ou a chamada
          falhar, cai pro calculo por diferenca
          (valor_venda - comissao_real - receita_liquida) como aproximacao.

        Se `ml_order_id` na verdade for um pack_id (a Tiny guarda isso em
        numero_ecommerce pra algumas compras combinadas - /orders/{id} da
        404 "Order do not exists" nesse caso), busca /packs/{id} e soma os
        `orders` de dentro dele em vez de um pedido so.
        """
        try:
            pedidos_ml = [self.obter_pedido(ml_order_id)]
        except MLApiError:
            pack = self.obter_pack(ml_order_id)
            pedidos_ml = [self.obter_pedido(str(o["id"])) for o in pack.get("orders", [])]

        valor_venda = 0.0
        comissao_real = 0.0
        receita_liquida = 0.0
        shipping_id = None
        anuncios: dict[str, str] = {}
        for pedido_ml in pedidos_ml:
            itens = pedido_ml.get("order_items", [])
            valor_venda += sum(item["unit_price"] * item["quantity"] for item in itens)
            comissao_real += sum(item.get("sale_fee") or 0.0 for item in itens)
            for order_item in itens:
                item_info = order_item.get("item") or {}
                seller_sku = item_info.get("seller_sku")
                anuncio_id = item_info.get("id")
                if seller_sku and anuncio_id:
                    anuncios[str(seller_sku)] = str(anuncio_id)
            for pagamento_resumo in pedido_ml.get("payments", []):
                if pagamento_resumo.get("status") != "approved":
                    continue
                pagamento = self.obter_pagamento(str(pagamento_resumo["id"]))
                receita_liquida += pagamento["transaction_details"]["net_received_amount"]
            if shipping_id is None:
                shipping_id = (pedido_ml.get("shipping") or {}).get("id")

        frete_real = round(valor_venda - comissao_real - receita_liquida, 2)
        if shipping_id:
            try:
                envio = self.obter_envio(str(shipping_id))
                list_cost = (envio.get("shipping_option") or {}).get("list_cost")
                if list_cost is not None:
                    frete_real = round(float(list_cost), 2)
            except MLApiError:
                logger.warning(
                    "Falha ao buscar envio %s do pedido %s - usando frete por diferenca (%.2f)",
                    shipping_id,
                    ml_order_id,
                    frete_real,
                )

        return DetalheFinanceiroPedido(
            receita_liquida=round(receita_liquida, 2),
            valor_venda=round(valor_venda, 2),
            comissao_real=round(comissao_real, 2),
            frete_real=frete_real,
            anuncios=anuncios,
        )


def _main():
    load_dotenv()
    logging.basicConfig(level=logging.INFO)

    parser = argparse.ArgumentParser(description="Depuracao do cliente Mercado Livre")
    parser.add_argument("--conta", required=True, metavar="CHAVE", help="Chave do canal Meli, ex.: meli_conta_2")
    parser.add_argument("--auth-url", action="store_true", help="Imprime a URL de autorizacao")
    parser.add_argument("--exchange-code", metavar="CODE", help="Troca o code por access_token/refresh_token")
    parser.add_argument("--debug-order", metavar="ORDER_ID", help="Imprime o JSON completo de um pedido")
    parser.add_argument("--debug-payment", metavar="PAYMENT_ID", help="Imprime o detalhe de um pagamento (Mercado Pago)")
    parser.add_argument("--debug-receita", metavar="ORDER_ID", help="Imprime a receita liquida exata de um pedido")
    args = parser.parse_args()

    redirect_uri = os.environ["ML_REDIRECT_URI"]

    if args.auth_url:
        print(montar_url_autorizacao(_env_app_id(args.conta), redirect_uri))
    elif args.exchange_code:
        tokens = trocar_code_por_token(
            args.conta, _env_app_id(args.conta), _env_client_secret(args.conta), args.exchange_code, redirect_uri
        )
        print(f"Tokens salvos em {_tokens_path(args.conta)}")
        print(json.dumps({k: v for k, v in tokens.items() if k != "access_token"}, indent=2))
    elif args.debug_order:
        cliente = MLClient(args.conta)
        pedido = cliente.obter_pedido(args.debug_order)
        print(json.dumps(pedido, indent=2, ensure_ascii=False))
    elif args.debug_payment:
        cliente = MLClient(args.conta)
        pagamento = cliente.obter_pagamento(args.debug_payment)
        print(json.dumps(pagamento, indent=2, ensure_ascii=False))
    elif args.debug_receita:
        cliente = MLClient(args.conta)
        receita = cliente.obter_receita_liquida_pedido(args.debug_receita)
        print(f"Receita liquida real do pedido {args.debug_receita}: R$ {receita:.2f}")
    else:
        parser.print_help()


if __name__ == "__main__":
    _main()
