from datetime import datetime, timedelta, timezone

import pytest

from atendimento import metricas
from atendimento.painel_servico import AcessoNegado, indicadores, respostas_automaticas
from atendimento.prazo import FUSO_BRASILIA
from atendimento.repositorio import RepoMemoria

AGORA = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # 12:00 em Brasilia
USER = {"usuario": "maria", "nome": "Maria"}


def iso(**atras):
    return (AGORA - timedelta(**atras)).isoformat()


def linha(status, criado, resolvido=None):
    return {"status": status, "canal": "shopee", "categoria": "x", "criado_em": criado, "resolvido_em": resolvido}


def test_periodos_contam_dias_do_calendario_de_brasilia():
    assert metricas.inicio_do_periodo("hoje", AGORA) == datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)  # 00:00 -03
    assert metricas.inicio_do_periodo("7d", AGORA) == datetime(2026, 12, 8, 3, 0, tzinfo=timezone.utc)
    assert metricas.inicio_do_periodo("30d", AGORA) == datetime(2026, 11, 15, 3, 0, tzinfo=timezone.utc)
    madrugada = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)  # 23:00 do dia 13 em Brasilia
    assert metricas.inicio_do_periodo("hoje", madrugada) == datetime(2026, 12, 13, 3, 0, tzinfo=timezone.utc)


def test_autonomia_por_periodo_ignora_descartadas_e_conta_pendentes_como_com_gente():
    linhas = [
        linha("enviada_auto", iso(hours=1)), linha("enviada_auto", iso(hours=2)),     # hoje
        linha("enviada", iso(hours=3)), linha("pendente", iso(hours=1)),              # hoje, com gente
        linha("descartada", iso(hours=2)),                                            # nao conta
        linha("enviada_auto", iso(days=3)), linha("enviada", iso(days=20)),           # 7d / 30d
        linha("enviada_auto", iso(days=40)),                                          # fora dos 30 dias
    ]
    por = {a["periodo"]: a for a in metricas.calcular(linhas, 1, agora=AGORA)["autonomia"]}
    assert (por["hoje"]["auto"], por["hoje"]["total"], por["hoje"]["pct"]) == (2, 4, 0.5)
    assert (por["7d"]["auto"], por["7d"]["total"]) == (3, 5)
    assert (por["30d"]["auto"], por["30d"]["total"]) == (3, 6)


def test_sem_mensagens_nao_inventa_percentual():
    d = metricas.calcular([], 0, agora=AGORA)
    assert all(a["pct"] is None and a["total"] == 0 for a in d["autonomia"]) and d["pendencias"]["pct"] is None


def test_pendencias_somam_a_fila_de_qualquer_data_contra_o_resolvido_no_periodo():
    linhas = [linha("enviada", iso(hours=30), resolvido=iso(hours=2)),   # criada ontem, resolvida hoje: conta como resolvida hoje
              linha("enviada_auto", iso(hours=1), resolvido=iso(hours=1)),
              linha("descartada", iso(hours=1), resolvido=iso(minutes=30)),
              linha("enviada", iso(days=3), resolvido=iso(days=3))]
    hoje = metricas.calcular(linhas, 3, "hoje", AGORA)["pendencias"]
    assert (hoje["abertas"], hoje["resolvidas"], hoje["pct"]) == (3, 3, 0.5)
    semana = metricas.calcular(linhas, 3, "7d", AGORA)["pendencias"]
    assert (semana["resolvidas"], semana["pct"]) == (4, 3 / 7)
    assert metricas.calcular(linhas, 0, "hoje", AGORA)["pendencias"]["pct"] == 0.0  # fila zerada


def _msg(repo, ref, status, criado=None, canal="shopee"):
    i = repo.inserir_mensagem({"canal": canal, "conta": "c", "ref_externa": ref, "ultima_msg_id": ref, "destinatario": "d",
                               "texto_cliente": f"pergunta {ref}", "categoria": "pre_venda_numeracao", "status": status,
                               "resposta_final": f"resposta {ref}", "confianca": 0.9})
    if criado:
        repo.mensagens[i]["criado_em"] = criado
    return i


def test_servico_calcula_com_o_repositorio_e_exige_login():
    repo = RepoMemoria()
    agora = datetime.now(timezone.utc).isoformat()
    _msg(repo, "1", "enviada_auto", agora)
    _msg(repo, "2", "enviada", agora)
    _msg(repo, "3", "pendente", agora)
    _msg(repo, "4", "enviada_auto", (datetime.now(timezone.utc) - timedelta(days=60)).isoformat())  # fora da janela
    d = indicadores(repo, USER)
    hoje = next(a for a in d["autonomia"] if a["periodo"] == "30d")
    assert (hoje["auto"], hoje["total"]) == (1, 3) and d["pendencias"]["abertas"] == 1
    with pytest.raises(AcessoNegado):
        indicadores(repo, None)
    with pytest.raises(AcessoNegado):
        respostas_automaticas(repo, None)


def test_respostas_automaticas_filtra_por_periodo_e_canal_e_traz_so_as_automaticas():
    repo = RepoMemoria()
    agora = datetime.now(timezone.utc)
    _msg(repo, "1", "enviada_auto", agora.isoformat())
    _msg(repo, "2", "enviada_auto", (agora - timedelta(days=10)).isoformat(), canal="ml_mensagem")
    _msg(repo, "3", "enviada", agora.isoformat())
    assert {m["ref_externa"] for m in respostas_automaticas(repo, USER, "tudo")} == {"1", "2"}
    assert {m["ref_externa"] for m in respostas_automaticas(repo, USER, "7d")} == {"1"}
    assert {m["ref_externa"] for m in respostas_automaticas(repo, USER, "tudo", "ml_mensagem")} == {"2"}
