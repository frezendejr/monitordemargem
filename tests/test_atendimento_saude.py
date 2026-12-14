from types import SimpleNamespace

from atendimento import saude
from atendimento.notificacao import NotificadorWhatsApp
from atendimento.repositorio import RepoMemoria

# respostas reais (resumidas) das APIs, conferidas em 14/12/2026
ML_CONTA_1 = {"seller_reputation": {"level_id": "5_green", "power_seller_status": None, "metrics": {
    "sales": {"period": "60 days", "completed": 1189}, "claims": {"rate": 0.0069, "value": 9},
    "delayed_handling_time": {"rate": 0.0008, "value": 1}, "cancellations": {"rate": 0.0061, "value": 8}}}}
ML_TUDO_BEM = {"seller_reputation": {"level_id": "5_green", "metrics": {
    "sales": {"completed": 125}, "claims": {"rate": 0, "value": 0}, "delayed_handling_time": {"rate": 0, "value": 0},
    "cancellations": {"rate": 0, "value": 0}}}}


def metrica(chave, atual, valor, comp):
    return {"metric_name": chave, "current_period": atual, "target": {"value": valor, "comparator": comp}}


SHOPEE_1 = {"overall_performance": {"rating": 3, "fulfillment_failed": 0, "listing_failed": 1, "custom_service_failed": 0}, "metric_list": [
    metrica("late_shipment_rate", 0.54, 5, "<"), metrica("response_rate", 61.11, 60, ">="), metrica("shop_rating", 4.86, 4.5, ">="),
    metrica("severe_listing_violations", 1, 0, "<="), metrica("counterfeit_ip_infringement", 1, 0, "<="),
    metrica("otdr_dd_rate", None, 85, ">="), metrica("saturday_shipment_rate", 37.29, 20, ">=")]}


def por_chave(reg, grupo=None):
    return {m["chave"] + ("|" + m["grupo"] if grupo else ""): m for m in reg["metricas"]}


def test_ml_verde_mas_perto_do_limite_fica_em_atencao_como_o_painel_do_ml():
    r = saude.avaliar_ml("meli_conta_1", ML_CONTA_1)
    assert (r["nivel"], r["reputacao"]) == ("atencao", "Verde")
    m = por_chave(r)
    assert m["cancellations"]["situacao"] == "atencao" and m["cancellations"]["texto_valor"] == "0,61% (8 de 1189 vendas)"
    assert m["claims"]["situacao"] == "ok" and m["claims"]["meta_texto"] == "até 2%" and m["delayed_handling_time"]["situacao"] == "ok"
    assert "Reputação verde" in r["resumo"] and "Canceladas por você" in r["resumo"]


def test_ml_conta_sem_nenhum_problema_fica_ok_e_cor_abaixo_do_verde_falha():
    assert saude.avaliar_ml("c", ML_TUDO_BEM)["nivel"] == "ok"
    amarela = {"seller_reputation": {**ML_TUDO_BEM["seller_reputation"], "level_id": "3_yellow"}}
    assert saude.avaliar_ml("c", amarela)["nivel"] == "falhou"
    clara = {"seller_reputation": {**ML_TUDO_BEM["seller_reputation"], "level_id": "4_light_green"}}
    assert saude.avaliar_ml("c", clara)["nivel"] == "atencao"
    estourou = {"seller_reputation": {"level_id": "5_green", "metrics": {"sales": {"completed": 100}, "claims": {"rate": 0.021, "value": 2}}}}
    assert por_chave(saude.avaliar_ml("c", estourou))["claims"]["situacao"] == "falhou"
    assert saude.avaliar_ml("c", {})["nivel"] == "sem_dados"


def test_shopee_vendedor_indicado_no_limite_fica_em_atencao_e_o_resto_vai_para_desempenho():
    r = saude.avaliar_shopee("shopee_1", SHOPEE_1)
    ind = {m["chave"]: m for m in r["metricas"] if m["grupo"] == "Vendedor Indicado"}
    assert ind["counterfeit_ip_infringement"]["situacao"] == "atencao"  # 1 e o maximo aceito (<= 1)
    assert ind["response_rate"]["situacao"] == "ok" and ind["shop_rating"]["situacao"] == "ok"  # 4,86 contra 4,20
    assert r["nivel"] == "atencao" and r["reputacao"] == "Nota geral Shopee: Bom"
    assert "Vendedor Indicado perto do limite: Anúncios falsificados excluídos" in r["resumo"]
    assert "Violações graves de anúncio" in r["resumo"] and "anúncios 1" in r["resumo"]
    chaves = {(m["grupo"], m["chave"]) for m in r["metricas"]}
    assert ("Desempenho da loja", "late_shipment_rate") in chaves and ("Desempenho da loja", "otdr_dd_rate") not in chaves  # sem dado: fora


def test_shopee_estourar_o_criterio_do_indicado_e_risco_e_nota_da_loja_usa_folga_de_um_decimo():
    ruim = {"metric_list": [metrica("counterfeit_ip_infringement", 2, 0, "<="), metrica("response_rate", 61, 60, ">="),
                            metrica("shop_rating", 4.25, 4.5, ">=")]}
    r = saude.avaliar_shopee("s", ruim)
    ind = {m["chave"]: m["situacao"] for m in r["metricas"] if m["grupo"] == "Vendedor Indicado"}
    assert ind == {"counterfeit_ip_infringement": "falhou", "response_rate": "ok", "shop_rating": "atencao"}  # 4,25 contra 4,20: a 0,05 do corte
    assert r["nivel"] == "falhou" and "em risco" in r["resumo"].lower()


def test_pioras_avisam_so_quando_a_conta_piora_ou_ja_chega_em_risco():
    ok = saude.avaliar_ml("meli_conta_2", ML_TUDO_BEM)
    assert saude.pioras(None, ok) == [] and saude.pioras(ok, ok) == []
    pior = saude.avaliar_ml("meli_conta_2", ML_CONTA_1)
    (aviso,) = saude.pioras(ok, pior)
    assert aviso.startswith("Mercado Livre · conta 2 passou para ATENÇÃO") and "Canceladas por você 0,61%" in aviso
    assert saude.pioras(pior, ok) == []  # melhorou: nada a avisar
    (risco,) = saude.pioras(None, saude.avaliar_ml("meli_conta_1", {"seller_reputation": {"level_id": "2_orange", "metrics": {}}}))
    assert "EM RISCO" in risco


class ClienteML:
    def __init__(self, dados): self.dados = dados
    def obter_reputacao(self): return self.dados


class Zap:
    def __init__(self): self.enviadas = []
    def __call__(self, telefone, texto): self.enviadas.append((telefone, texto))


def test_executar_grava_o_retrato_e_avisa_a_piora_por_whatsapp_sem_dado_de_cliente():
    repo = RepoMemoria()
    repo.usuarios["ana"] = {"usuario": "ana", "nome": "Ana", "telefone": "5541999990000", "avisar": True, "ativo": True}
    zap = Zap()
    notificador = NotificadorWhatsApp(repo, link_painel=None, provider="callmebot", enviar=zap)
    config = SimpleNamespace(ml_ativo=True, shopee_ativo=False, ml_contas=("meli_conta_1",), shopee_lojas=(), shopee_ambiente="prod")
    dados = {"v": ML_TUDO_BEM}
    fabrica = lambda conta: ClienteML(dados["v"])
    r1 = saude.executar(config, repo, notificador, fabrica_ml=fabrica)
    assert r1["contas"] == 1 and r1["avisos"] == [] and zap.enviadas == []
    dados["v"] = ML_CONTA_1  # piorou
    r2 = saude.executar(config, repo, notificador, fabrica_ml=fabrica)
    assert r2["enviado"] is True and len(zap.enviadas) == 1
    assert zap.enviadas[0][1].startswith("Saúde das contas: Mercado Livre · conta 1 passou para ATENÇÃO")
    assert [r["nivel"] for r in repo.obter_saude()] == ["atencao"]
    r3 = saude.executar(config, repo, notificador, fabrica_ml=fabrica)  # nada novo: nao repete o aviso
    assert r3["avisos"] == [] and len(zap.enviadas) == 1


def test_conta_que_falha_na_coleta_vai_para_erros_e_nao_apaga_o_retrato_antigo():
    repo = RepoMemoria()
    config = SimpleNamespace(ml_ativo=True, shopee_ativo=False, ml_contas=("meli_conta_1", "meli_conta_2"), shopee_lojas=(), shopee_ambiente="prod")

    def fabrica(conta):
        if conta == "meli_conta_2":
            raise RuntimeError("token vencido")
        return ClienteML(ML_TUDO_BEM)

    r = saude.executar(config, repo, None, fabrica_ml=fabrica)
    assert r["contas"] == 1 and "meli_conta_2" in r["erros"][0] and "token vencido" in r["erros"][0]
    assert [x["conta"] for x in repo.obter_saude()] == ["meli_conta_1"]


def test_chip_da_conta_resume_em_uma_linha():
    ml = saude.avaliar_ml("meli_conta_1", ML_CONTA_1)
    assert saude.chip_da_conta(ml) == ("Mercado Livre 1", "verde · canceladas por você 0,61%")
    assert saude.chip_da_conta(saude.avaliar_ml("meli_conta_4", ML_TUDO_BEM)) == ("Mercado Livre 4", "verde · tudo certo")
    titulo, detalhe = saude.chip_da_conta(saude.avaliar_shopee("shopee_1", SHOPEE_1))
    assert titulo == "Shopee 1" and detalhe.startswith("Indicado: anúncios falsificados excluídos 1")
