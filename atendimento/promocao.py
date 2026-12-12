"""Promocao de categorias de 'revisar' para 'auto' depois de provarem acerto na revisao humana."""

from __future__ import annotations

import logging

from atendimento.config import Config
from atendimento.modelos import CATEGORIA_NUNCA_AUTO

logger = logging.getLogger(__name__)


def avaliar_promocoes(repo, config: Config) -> list[str]:
    """Promove cada categoria que tenha >= min_revisoes respostas enviadas pelo painel e taxa de
    aprovacao sem edicao >= taxa_aprovacao. Devolve as categorias promovidas agora.

    - So conta respostas revisadas por pessoa (status 'enviada'); envios automaticos nao contam.
    - Categoria corrigida pelo humano ou texto editado contam como revisao COM edicao, na categoria
      que o Claude sugeriu (ver repositorio._contagens).
    - 'outro' nunca e promovida. Nao ha rebaixamento automatico (o painel permite voltar para revisar).
    - Desligavel com PROMOCAO_AUTOMATICA=0.
    """
    if not config.promocao_automatica:
        return []
    modos = repo.obter_modos()
    promovidas = []
    for categoria, c in repo.contagens_treino().items():
        if categoria == CATEGORIA_NUNCA_AUTO or modos.get(categoria) != "revisar":
            continue
        if c["revisoes"] < config.min_revisoes:
            continue
        taxa = c["sem_edicao"] / c["revisoes"]
        if taxa + 1e-9 >= config.taxa_aprovacao:
            repo.definir_modo(categoria, "auto")
            promovidas.append(categoria)
            logger.info("Categoria %s promovida para auto (%d revisoes, %.0f%% sem edicao)",
                        categoria, c["revisoes"], taxa * 100)
    return promovidas
