"""Trava entre processos para a renovacao de tokens do ML/Shopee.

O refresh_token e de uso unico: se o monitor e o agente de atendimento renovarem ao mesmo tempo,
um deles usa um refresh_token que o outro ja invalidou e a autorizacao da conta quebra. Quem pega a
trava RELE os tokens antes de renovar (o outro processo pode ter acabado de renovar).

Funciona entre processos da mesma maquina (VM da Oracle). Entre maquinas diferentes (GitHub Actions
com tokens no Supabase) nao ha como travar aqui; la o risco continua o mesmo de antes.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

ESPERA_MAXIMA_S = 30.0
TRAVA_OBSOLETA_S = 60.0  # trava deixada por um processo que morreu


def _caminho(nome: str) -> Path:
    seguro = re.sub(r"[^A-Za-z0-9_.-]", "_", nome)
    return Path(tempfile.gettempdir()) / f"margin_monitor_refresh_{seguro}.lock"


@contextmanager
def trava_renovacao(nome: str, espera_maxima: float = ESPERA_MAXIMA_S, obsoleta: float = TRAVA_OBSOLETA_S):
    path = _caminho(nome)
    fd = None
    inicio = time.monotonic()
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > obsoleta:
                    path.unlink(missing_ok=True)
                    continue
            except OSError:
                continue
            if time.monotonic() - inicio >= espera_maxima:
                logger.warning("Trava de renovacao '%s' ocupada por mais de %.0fs - seguindo sem ela", nome, espera_maxima)
                break
            time.sleep(0.2)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
            path.unlink(missing_ok=True)
