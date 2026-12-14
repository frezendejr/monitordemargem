"""Programa do agente de atendimento (roda na VM da Oracle, junto do monitor de margem).

    python -m atendimento.agente              # repete a cada INTERVALO_SEGUNDOS ate receber SIGTERM/Ctrl+C
    python -m atendimento.agente --uma-vez    # um unico ciclo (para teste)

Tudo comeca em modo "revisar": nada e enviado sem aprovacao no painel ate uma categoria ser promovida.
"""

from __future__ import annotations

import argparse
import logging
import os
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

SAUDE_INTERVALO_S = int(os.environ.get("SAUDE_INTERVALO_MIN", "30") or 30) * 60


def conferir_saude(config: Config, repo, notificador) -> None:
    """Retrato da saude das contas (reputacao do ML, Vendedor Indicado da Shopee). Falha aqui nunca para o atendimento."""
    from atendimento import saude

    try:
        r = saude.executar(config, repo, notificador)
        logger.info("Saude das contas: %d conta(s), %d aviso(s)%s", r["contas"], len(r["avisos"]), " (enviado)" if r["enviado"] else "")
        for erro in r["erros"]:
            logger.warning("Saude das contas: %s", erro)
    except Exception as exc:
        logger.warning("Saude das contas falhou (a tabela margin_monitor_saude_contas existe? rode supabase_schema_saude_contas.sql): %s", exc)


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
    ultima_saude = float("-inf")
    while not parar.is_set():
        inicio = time.monotonic()
        if inicio - ultima_saude >= SAUDE_INTERVALO_S and not args.uma_vez:
            ultima_saude = inicio
            conferir_saude(config, repo, notificador)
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
