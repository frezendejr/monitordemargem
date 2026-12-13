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
    "sem_conteudo",  # so por codigo (atendimento/sem_conteudo.py): botao de chat / saudacao, sem pergunta
    "outro",
)
CATEGORIA_NUNCA_AUTO = "outro"  # sempre revisa, nunca e promovida
CATEGORIAS_SO_CODIGO = ("sem_conteudo",)  # o modelo nunca escolhe; quem detecta e o codigo
CATEGORIAS_DO_MODELO = tuple(c for c in CATEGORIAS if c not in CATEGORIAS_SO_CODIGO)
# Modo de uma categoria que nunca foi salva no banco (o padrao das demais e "revisar").
MODO_INICIAL = {"sem_conteudo": "auto"}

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
