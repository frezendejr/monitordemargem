"""Aviso no celular da equipe quando ha mensagens esperando revisao.

Reaproveita os envios de WhatsApp do alerts.py (Z-API, Meta ou CallMeBot) e as credenciais que o
monitor de margem ja usa. O texto leva so a QUANTIDADE e o link do painel: nunca nome, texto ou dado
de cliente (o WhatsApp nao e canal para isso).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


class SemDestinatario(Exception):
    """Nenhum funcionario ativo com telefone e aviso ligado."""


def provider_padrao() -> str:
    """AVISO_WHATSAPP_PROVIDER, senao o provider do config.yaml dos alertas de margem, senao callmebot."""
    env = (os.environ.get("AVISO_WHATSAPP_PROVIDER") or "").strip().lower()
    if env:
        return env
    try:
        import yaml

        caminho = Path(__file__).resolve().parents[1] / "config.yaml"
        if caminho.exists():
            dados = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
            return str(((dados.get("alertas") or {}).get("whatsapp") or {}).get("provider") or "callmebot")
    except Exception:
        logger.warning("Nao consegui ler o provider de WhatsApp do config.yaml; usando callmebot")
    return "callmebot"


def _enviador_padrao(provider: str):
    import alerts

    funcoes = {
        "zapi": alerts._enviar_whatsapp_zapi,
        "meta": alerts._enviar_whatsapp_meta,
        "callmebot": alerts._enviar_whatsapp_callmebot,
    }
    if provider not in funcoes:
        raise ValueError(f"Provider de WhatsApp desconhecido: {provider}")
    return funcoes[provider]


def montar_texto(pendentes: list[dict], link: str | None) -> str:
    erros = sum(1 for m in pendentes if m.get("status") == "erro")
    novas = len(pendentes) - erros
    partes = []
    if novas:
        partes.append(f"{novas} mensagem(ns) de cliente aguardando aprovacao")
    if erros:
        partes.append(f"{erros} resposta(s) com erro de envio")
    texto = "Atendimento: " + " e ".join(partes) + "."
    return f"{texto} Abra o painel: {link}" if link else texto


def _descrever(exc: Exception) -> str:
    if isinstance(exc, KeyError) and exc.args:
        return (f"falta {exc.args[0]} no .env da VM (no CallMeBot, a pessoa precisa ativar o numero "
                "e a chave que ela recebe vai nessa variavel)")
    return f"{type(exc).__name__}: {exc}"


class NotificadorWhatsApp:
    def __init__(self, repo, link_painel: str | None = None, provider: str | None = None, enviar=None):
        self.repo = repo
        self.link = link_painel or os.environ.get("PAINEL_URL") or None
        self._provider = provider
        self._enviar = enviar

    def avisar(self, pendentes: list[dict]) -> None:
        """Manda para cada funcionario ativo com aviso ligado. Basta UM envio ter dado certo para
        considerar avisado (evita repetir para quem ja recebeu); se todos falharem, levanta."""
        self._entregar(montar_texto(pendentes, self.link))

    def avisar_texto(self, texto: str) -> None:
        """Mesmo envio, com texto livre (ex.: saude das contas). Nunca leva dado de cliente."""
        self._entregar(texto)

    def _entregar(self, texto: str) -> None:
        destinos = [u for u in self.repo.listar_usuarios() if u.get("avisar") and u.get("telefone")]
        if not destinos:
            raise SemDestinatario("Nenhum funcionario com telefone e aviso ligado (ver criar_usuario_atendimento.py)")
        enviar = self._enviar or _enviador_padrao(self._provider or provider_padrao())
        enviados, falhas = 0, []
        for u in destinos:
            try:
                enviar(u["telefone"], texto)
                enviados += 1
            except Exception as exc:  # um numero com problema nao pode impedir os outros
                falhas.append(f"{u['usuario']}: {_descrever(exc)}")
        if not enviados:
            raise RuntimeError("Nenhum aviso foi entregue: " + "; ".join(falhas))
