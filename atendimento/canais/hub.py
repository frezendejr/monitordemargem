"""Reune as contas dos marketplaces: coleta o que espera resposta e envia respostas."""

from __future__ import annotations

import logging

from atendimento.canais.base import Coleta, ErroEnvio
from atendimento.canais.mercadolivre import ColetorML
from atendimento.canais.shopee import ColetorShopee
from atendimento.config import Config
from atendimento.modelos import LIMITE_CARACTERES, familia_canal

logger = logging.getLogger(__name__)


def _fabrica_ml(conta: str):
    from ml_client import MLClient

    return MLClient(conta)


def _fabrica_shopee(loja: str, ambiente: str):
    from shopee_client import ShopeeClient

    return ShopeeClient(loja, ambiente=ambiente)


class Canais:
    """`fabrica_ml(conta)` e `fabrica_shopee(loja, ambiente)` podem ser trocadas nos testes."""

    def __init__(self, config: Config, fabrica_ml=None, fabrica_shopee=None):
        self.config = config
        self._fabrica_ml = fabrica_ml or _fabrica_ml
        self._fabrica_shopee = fabrica_shopee or _fabrica_shopee
        self._ml: dict[str, ColetorML] = {}
        self._shopee: dict[str, ColetorShopee] = {}

    # --- coletores por conta (criados sob demanda e reaproveitados) -----

    def _coletor_ml(self, conta: str) -> ColetorML:
        if conta not in self._ml:
            self._ml[conta] = ColetorML(self._fabrica_ml(conta), conta, self.config.ml_agent_user_id)
        return self._ml[conta]

    def _coletor_shopee(self, loja: str) -> ColetorShopee:
        if loja not in self._shopee:
            self._shopee[loja] = ColetorShopee(self._fabrica_shopee(loja, self.config.shopee_ambiente), loja)
        return self._shopee[loja]

    # --- coleta ---------------------------------------------------------

    def coletar(self) -> Coleta:
        """Uma passada por todas as contas ativas. Erro numa conta vira texto em `erros`
        e as outras seguem normalmente (canal desligado nem e consultado)."""
        coleta = Coleta()
        if self.config.shopee_ativo:
            for loja in self.config.shopee_lojas:
                self._coletar_conta(coleta, f"Shopee {loja}", lambda loja=loja: self._coletor_shopee(loja).coletar())
        if self.config.ml_ativo:
            for conta in self.config.ml_contas:
                self._coletar_conta(coleta, f"ML {conta}", lambda conta=conta: self._coletor_ml(conta).coletar())
        return coleta

    @staticmethod
    def _coletar_conta(coleta: Coleta, nome: str, fn) -> None:
        try:
            coleta.entradas.extend(fn())
        except Exception as exc:
            logger.warning("Coleta falhou em %s: %s", nome, exc)
            coleta.erros.append(f"{nome}: {type(exc).__name__}: {exc}")

    # --- envio ----------------------------------------------------------

    def enviar(self, mensagem: dict, texto: str) -> None:
        """Envia `texto` como resposta da `mensagem` (registro de atendimento_mensagens).
        Levanta ErroEnvio em qualquer falha; quem chama grava status 'erro'."""
        texto = (texto or "").strip()
        canal = mensagem["canal"]
        if not texto:
            raise ErroEnvio("Texto vazio")
        limite = LIMITE_CARACTERES.get(canal)
        if limite is None:
            raise ErroEnvio(f"Canal desconhecido: {canal}")
        if len(texto) > limite:
            raise ErroEnvio(f"Texto com {len(texto)} caracteres; o limite de {canal} e {limite}")
        familia = familia_canal(canal)
        if familia == "shopee" and not self.config.shopee_ativo:
            raise ErroEnvio("Canal Shopee esta desligado (SHOPEE_ATIVO=0)")
        if familia == "ml" and not self.config.ml_ativo:
            raise ErroEnvio("Canal Mercado Livre esta desligado (ML_ATIVO=0)")
        conta = mensagem["conta"]
        try:
            if familia == "shopee":
                self._coletor_shopee(conta).enviar(
                    mensagem["ref_externa"], mensagem.get("destinatario") or "", mensagem["ultima_msg_id"], texto
                )
            else:
                self._coletor_ml(conta).enviar(
                    canal, mensagem["ref_externa"], mensagem.get("destinatario") or "", texto
                )
        except ErroEnvio:
            raise
        except Exception as exc:
            raise ErroEnvio(f"{type(exc).__name__}: {exc}") from exc
