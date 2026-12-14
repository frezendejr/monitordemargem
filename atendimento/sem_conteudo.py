"""Mensagem que nao tem pergunta nenhuma (o botao 'Conversar com Vendedor' da Shopee, ou so um 'oi').

Nao precisa do Claude nem de revisao: o robo manda sempre o mesmo texto curto pedindo a duvida do cliente.
A deteccao e por codigo (lista fechada de frases), nao pelo modelo, para nunca confundir com uma pergunta de verdade.
Fica em modo 'auto' desde o inicio (modelos.MODO_INICIAL); a equipe pode voltar para 'revisar' na aba Treino.
"""

from __future__ import annotations

import re
import unicodedata

from atendimento import checagens
from atendimento.cerebro import Analise

CATEGORIA = "sem_conteudo"
CANAIS_COM_RESPOSTA_PADRAO = ("shopee", "ml_mensagem")  # pergunta publica do ML sempre tem texto

RESPOSTA = (
    "Olá, tudo bem? Seja bem-vindo(a) à AMOSHOES! Recebemos o seu contato, mas a mensagem chegou sem a sua dúvida. "
    "Escreva aqui no chat o que você precisa sobre o produto ou o pedido que respondemos o quanto antes."
)

_FRASES = (
    "conversar com o vendedor", "conversar com vendedor", "falar com o vendedor", "falar com vendedor",
    "converse com o vendedor", "converse com vendedor", "chat com o vendedor", "chat com vendedor",
    "chat with seller", "bom dia", "boa tarde", "boa noite", "ola", "oi", "oie", "opa", "ei", "eai", "e ai",
)
_PADRAO = re.compile(r"\b(?:" + "|".join(re.escape(f) for f in sorted(_FRASES, key=len, reverse=True)) + r")\b")


def _normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", sem_acento.lower())).strip()


def sem_pergunta(texto: str) -> bool:
    """True so se o texto e feito APENAS de frases conhecidas (botao de chat, saudacao), pontuacao e emojis."""
    norm = _normalizar(texto)
    if not norm or not _PADRAO.search(norm):
        return False
    return not _PADRAO.sub(" ", norm).strip()


def analisar(canal: str, contexto: dict, texto_cliente: str) -> Analise | None:
    """Analise pronta (confianca maxima, sem nota) ou None quando o caso NAO e esse e o Claude deve analisar.

    Tambem devolve None quando ja ha uma conversa de verdade (o cliente escreveu algo com conteudo antes) ou quando
    a ultima resposta da loja ja foi este mesmo texto (nao repete: vai para uma pessoa olhar)."""
    if canal not in CANAIS_COM_RESPOSTA_PADRAO or not sem_pergunta(texto_cliente):
        return None
    historico = (contexto or {}).get("historico") or []
    if any(m.get("de") == "cliente" and not sem_pergunta(m.get("texto", "")) for m in historico):
        return None
    if any(m.get("de") == "loja" and m.get("texto", "").strip() == RESPOSTA for m in historico[-3:]):
        return None
    return Analise(CATEGORIA, RESPOSTA, 1.0, "", tuple(checagens.checar(RESPOSTA, canal)))
