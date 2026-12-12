"""Exemplos iniciais de treino (origem 'seed'), da especificacao do agente.
`canal`: None = vale para qualquer canal; 'shopee' ou 'ml' = so aquele."""

from __future__ import annotations

# (categoria, canal, pergunta do cliente, resposta)
SEEDS: list[tuple[str, str | None, str, str]] = [
    ("pre_venda_medida", None, "Quantos cm é o salto? (texana Vizzano)",
     "Olá, tudo bem? O salto é de 8 cm, em modelo bloco, o que dá mais estabilidade e segurança ao caminhar."),
    ("pre_venda_medida", None, "Circunferência do cano no 35 ou 36? (cano alto Via Marte)",
     "Olá, tudo bem? A circunferência do cano nas numerações 35 e 36 fica em torno de 36 a 37 cm na panturrilha. "
     "É uma bota de cano alto da Via Marte, com ótimo acabamento e que veste muito bem."),
    ("pre_venda_material", None, "Tem zíper ou só cadarço? (coturno Dakota)",
     "Boa tarde. A bota tem fechamento por zíper lateral, o que facilita na hora de calçar e tirar, além do cadarço para ajuste."),
    ("pre_venda_material", None, "É original?",
     "Olá, tudo bem? Nossos produtos são originais e com nota fiscal."),
    ("pre_venda_numeracao", None, "Tem 33? (Modare)",
     "Olá, tudo bem? Este modelo está disponível a partir do número 34."),
    ("pre_venda_numeracao", None, "Uso 36, pego 36 ou 37? (babuche Moleca)",
     "Olá, tudo bem? O babuche tem forma um pouco menor. Se gosta bem ajustado, o 36 atende; "
     "se prefere mais folga, o 37 é a melhor escolha."),
    ("pre_venda_numeracao", None, "Tem o 40?",
     "Olá, tudo bem? A numeração disponível é a que aparece para seleção no anúncio. "
     "Se o 40 não aparece, está esgotado no momento."),
    ("pre_venda_outros", None, "Por quanto sai?",
     "Olá, tudo bem? O valor atualizado, com eventuais promoções, aparece direto na página do anúncio."),
    ("entrega_prazo", None, "Chega até sexta?",
     "Olá, tudo bem? O prazo de entrega é calculado pela própria plataforma para o seu endereço. "
     "Você confere a previsão no anúncio informando o CEP e depois acompanha pelo pedido."),
    ("dano_transporte", "shopee", "A caixa chegou amassada e a bota torta.",
     "Olá, tudo bem? Sinto muito por isso. Danos no transporte são tratados diretamente pela Shopee e pela transportadora. "
     "Registre em Central de Ajuda > Meus Pedidos > Reportar Problema e anexe fotos da embalagem e do produto, "
     "para que o caso seja resolvido com agilidade."),
    ("defeito_produto", "shopee", "O solado descolou.",
     "Olá, tudo bem? Lamento pelo ocorrido. Para analisarmos, envie fotos mostrando o ponto onde o solado descolou "
     "e registre em Central de Ajuda > Meus Pedidos > Reportar Problema, anexando as imagens."),
    ("defeito_produto", "ml", "Estragou com 1 mês de uso.",
     "Olá, tudo bem? Lamento pelo ocorrido. Envie fotos do problema e registre o caso em Minhas compras, "
     "abrindo esta compra e indo em Preciso de ajuda."),
    ("item_errado_troca", "shopee", "Veio a cor errada.",
     "Olá, tudo bem? Para resolvermos da forma certa, envie uma foto do produto recebido e abra a solicitação "
     "em Meus Pedidos, na opção de devolução/troca."),
    ("agradecimento", None, "Obrigada!",
     "Nós que agradecemos. Desejamos um ótimo dia!"),
]


def carregar_seeds(repo) -> int:
    """Grava os seeds que ainda nao existem (comparando categoria+canal+pergunta).
    Idempotente: rodar de novo nao duplica. Devolve quantos foram inseridos."""
    inseridos = 0
    for categoria, canal, pergunta, resposta in SEEDS:
        existentes = {
            (e["canal"], e["pergunta"])
            for e in repo.listar_exemplos(categoria, "shopee", limite=1000)
            + repo.listar_exemplos(categoria, "ml_pergunta", limite=1000)
            if e["origem"] == "seed"
        }
        if (canal, pergunta) in existentes:
            continue
        repo.inserir_exemplo(categoria, canal, pergunta, resposta, "seed")
        inseridos += 1
    return inseridos
