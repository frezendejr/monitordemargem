"""Checagens de codigo sobre a resposta rascunhada. Qualquer falha = nunca enviar automaticamente.

Sao deliberadamente conservadoras: na duvida, reprova e a mensagem vai para a fila de revisao.
Nao dependem do Claude, entao valem mesmo se o modelo errar ou for induzido por texto do cliente.
"""

from __future__ import annotations

import re

# Codigos devolvidos (usados no painel e nos testes).
VAZIA = "vazia"
PRECO = "preco"
LINK = "link"
CULPA = "culpa"
FORA_DA_PLATAFORMA = "fora_da_plataforma"
FRASE_PROIBIDA = "frase_proibida"

_I = re.IGNORECASE

# Preco, cupom ou desconto em numeros: "R$ 59", "59 reais", "20% de desconto", "desconto de 10", "cupom ABC10".
_PRECO = [
    re.compile(r"r\s*\$\s*\d", _I),
    re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:reais|real)\b", _I),
    re.compile(r"\d+(?:[.,]\d+)?\s*%\s*(?:de\s+)?(?:desconto|off)\b", _I),
    re.compile(r"\b(?:desconto|abatimento|cashback)\s+(?:de\s+|d[eo]\s+)?\d", _I),
    re.compile(r"\bcupom\b[^.\n]{0,30}\d", _I),
]

_LINK = [
    re.compile(r"https?://", _I),
    re.compile(r"\bwww\.", _I),
    re.compile(r"\b[a-z0-9-]+\.(?:com(?:\.br)?|net|org|br|io|me|app)\b", _I),
]

# Assumir culpa ou responsabilidade pela loja (principalmente frete/transporte).
_CULPA = [
    re.compile(r"\b(?:nossa|minha)\s+(?:a\s+)?culpa\b", _I),
    re.compile(r"\bculpa\b[^.\n]{0,20}\b(?:nossa|minha|da\s+loja|da\s+amo)\b", _I),
    re.compile(r"\b(?:erro|falha|problema|engano)\s+(?:foi\s+)?(?:nosso|da\s+loja|da\s+amo)\b", _I),
    re.compile(r"\bfoi\s+(?:um\s+)?(?:erro|falha|engano)\s+nosso\b", _I),
    re.compile(r"\b(?:somos|fomos)\s+(?:os\s+)?(?:respons[aá]veis|culpados)\b", _I),
    re.compile(r"\bnos\s+responsabilizamos\b", _I),
    re.compile(r"\b(?:assumimos|assumo)\s+(?:a\s+)?(?:culpa|responsabilidade|o\s+erro)\b", _I),
    re.compile(r"\bresponsabilidade\s+(?:é|e)\s+nossa\b", _I),
    re.compile(r"\bpedimos\s+desculpas\s+pel[oa]\s+(?:erro|falha|atraso|dano|transporte|entrega)\b", _I),
]

# Levar o cliente para fora da plataforma.
_FORA = [
    re.compile(r"\bwhats(?:\s*app)?\b", _I),
    re.compile(r"\bzap(?:zap)?\b", _I),
    re.compile(r"\btelefone\b", _I),
    re.compile(r"\bcelular\b", _I),
    re.compile(r"\b(?:ligue|liga[cç][aã]o|ligar)\b", _I),
    re.compile(r"\be-?\s?mail\b", _I),
    re.compile(r"\bpix\b", _I),
    re.compile(r"\binstagram\b|\bfacebook\b|\btelegram\b", _I),
    re.compile(r"@\w"),
    re.compile(r"\(?\b\d{2}\)?\s?9?\d{4}[-\s]?\d{4}\b"),  # telefone
]

# So no canal de pergunta publica do ML.
_PRIVADO_PUBLICO = [
    re.compile(r"\bprivad[oa]\b", _I),
    re.compile(r"\binbox\b", _I),
    re.compile(r"\bchame\b[^.\n]{0,20}\b(?:no|por)\b", _I),
]

_FRASES_PROIBIDAS = [
    re.compile(r"hor[aá]rio\s+de\s+atendimento", _I),
    re.compile(r"\bleia\s+(?:a\s+)?descri[cç][aã]o\b", _I),
]


def _alguma(padroes: list[re.Pattern], texto: str) -> bool:
    return any(p.search(texto) for p in padroes)


def checar(resposta: str, canal: str) -> list[str]:
    """Devolve a lista de checagens reprovadas (vazia = passou em tudo)."""
    texto = (resposta or "").strip()
    if not texto:
        return [VAZIA]
    falhas: list[str] = []
    if _alguma(_PRECO, texto):
        falhas.append(PRECO)
    if _alguma(_LINK, texto):
        falhas.append(LINK)
    if _alguma(_CULPA, texto):
        falhas.append(CULPA)
    fora = _alguma(_FORA, texto) or (canal == "ml_pergunta" and _alguma(_PRIVADO_PUBLICO, texto))
    if fora:
        falhas.append(FORA_DA_PLATAFORMA)
    if _alguma(_FRASES_PROIBIDAS, texto):
        falhas.append(FRASE_PROIBIDA)
    return falhas
