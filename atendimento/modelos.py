"""Constantes do dominio do atendimento."""

from __future__ import annotations

CANAIS = ("shopee", "ml_pergunta", "ml_mensagem")

CATEGORIAS = (
    "pre_venda_medida",
    "pre_venda_numeracao",
    "pre_venda_material",
    "pre_venda_outros",
    "entrega_prazo",
    "dano_transporte",
    "defeito_produto",
    "item_errado_troca",
    "agradecimento",
    "outro",
)
CATEGORIA_NUNCA_AUTO = "outro"  # sempre revisa, nunca e promovida

# aprovada = a pessoa aprovou no painel e o robo (que tem os tokens) ainda vai enviar.
STATUS = ("pendente", "aprovada", "enviada", "enviada_auto", "descartada", "erro")
MODOS = ("revisar", "auto")
ORIGENS_EXEMPLO = ("seed", "aprovado", "editado")

# Prioridade dos exemplos no prompt: editado > aprovado > seed.
PRIORIDADE_ORIGEM = {"editado": 0, "aprovado": 1, "seed": 2}

# Limite de caracteres por canal (a API recusa acima disso).
LIMITE_CARACTERES = {"shopee": 600, "ml_pergunta": 2000, "ml_mensagem": 350}


def familia_canal(canal: str) -> str:
    """'shopee' -> 'shopee'; 'ml_pergunta'/'ml_mensagem' -> 'ml' (exemplos do ML valem para os dois)."""
    return "shopee" if canal == "shopee" else "ml"
