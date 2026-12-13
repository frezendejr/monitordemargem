"""Programa do agente de atendimento (roda na VM da Oracle, junto do monitor de margem).

    python -m atendimento.agente              # repete a cada INTERVALO_SEGUNDOS ate receber SIGTERM/Ctrl+C
    python -m atendimento.agente --uma-vez    # um unico ciclo (para teste)

Tudo comeca em modo "revisar": nada e enviado sem aprovacao no painel ate uma categoria ser promovida.
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time

from dotenv import load_dotenv

from atendimento.canais.hub import Canais
from atendimento.cerebro import Cerebro
from atendimento.ciclo import executar_ciclo
from atendimento.config import Config
from atendimento.notificacao import NotificadorWhatsApp
from atendimento.repositorio import RepoSupabase
from atendimento.seeds import carregar_seeds

logger = logging.getLogger("atendimento.agente")


def montar(config: Config, notificador=None):
    repo = RepoSupabase()
    return repo, Canais(config), Cerebro(config, repo), notificador or NotificadorWhatsApp(repo)


def preparar(repo) -> int:
    """Grava as respostas-modelo iniciais (seeds) que ainda faltam no banco. Idempotente: nao duplica.
    O robo as le do banco a cada analise; sem isso o Claude responderia so com as regras."""
    inseridos = carregar_seeds(repo)
    if inseridos:
        logger.info("Respostas-modelo iniciais gravadas: %d", inseridos)
    return inseridos


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uma-vez", action="store_true", help="roda um ciclo e sai")
    args = ap.parse_args(argv)

    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = Config.do_ambiente()
    repo, canais, cerebro, notificador = montar(config)
    preparar(repo)

    parar = threading.Event()
    for sinal in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sinal, lambda *_: parar.set())

    logger.info("Agente iniciado (modelo=%s, intervalo=%ss, shopee=%s, ml=%s)",
                config.modelo, config.intervalo_segundos, config.shopee_ativo, config.ml_ativo)
    while not parar.is_set():
        inicio = time.monotonic()
        try:
            resumo = executar_ciclo(config, repo, canais, cerebro, notificador)
            logger.info("Ciclo: %s", resumo.linha())
            for erro in resumo.erros_coleta:
                logger.warning("Coleta: %s", erro)
        except Exception:
            logger.exception("Ciclo falhou; tento de novo no proximo")
        if args.uma_vez:
            break
        parar.wait(max(5.0, config.intervalo_segundos - (time.monotonic() - inicio)))
    logger.info("Agente encerrado")


if __name__ == "__main__":
    main()
