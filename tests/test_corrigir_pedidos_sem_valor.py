"""Correcao, pelo GitHub Actions, dos pedidos da Amazon gravados com venda R$ 0,00.
Caso real: 927064023 (minibike vendida a R$ 117,79 em 29/12/2026) gravado com margem
-R$ 58,27. O pedido 927059971, mesmo produto e preco, entrou certo no monitor na
vespera (imposto 4,71, comissao 17,67, frete 19,95, margem 21,69) e serve de gabarito."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import corrigir_pedidos_sem_valor as job
import monitor_cloud
import supabase_writer
from tiny_client import TinyApiError, TinyClient

CUSTOS = {"minibike-c1-dba": 53.77, "915238": 95.93}


def _pedido(valor: str, sku: str = "minibike-c1-dba", situacao: str = "Enviado") -> dict:
    return {
        "total_pedido": valor,
        "numero_ecommerce": "702-6886461-9589051",
        "data_pedido": "29/12/2026",
        "situacao": situacao,
        "itens": [{"item": {"codigo": sku, "id_produto": "1", "quantidade": "1.00", "valor_unitario": valor}}],
    }


class _TinyFake:
    montar_itens = staticmethod(TinyClient.montar_itens)

    def __init__(self, pedidos: dict):
        self._pedidos = pedidos
        self.lidos: list[str] = []

    def obter_pedido_completo(self, id_tiny):
        self.lidos.append(id_tiny)
        pedido = self._pedidos[id_tiny]
        if isinstance(pedido, Exception):
            raise pedido
        return pedido


@pytest.fixture
def gravacoes(monkeypatch):
    chamadas = []
    monkeypatch.setattr(
        supabase_writer, "enviar_itens", lambda conta, res, **k: chamadas.append(("itens", conta, res, k))
    )
    monkeypatch.setattr(
        supabase_writer, "enviar_pedido", lambda conta, res, **k: chamadas.append(("pedido", conta, res, k))
    )

    def _nao_pode_alertar(*a, **k):
        raise AssertionError("este job nao manda alerta")

    monkeypatch.setattr(monitor_cloud, "enviar_whatsapp", _nao_pode_alertar)
    monkeypatch.setattr(monitor_cloud, "enviar_email", _nao_pode_alertar)
    monkeypatch.setattr(job, "_custos_da_venda", lambda pedidos: {})
    return chamadas


def _zerados(monkeypatch, *linhas):
    dados = [{"numero_pedido": n, "conta_tiny": c, "canal": k} for n, c, k in linhas]
    monkeypatch.setattr(job, "_pedidos_gravados_sem_valor", lambda desde: dados)


def _amazon(numero):
    return (numero, "conta_inamorato", "amazon")


def test_aplicar_grava_a_conta_igual_a_do_pedido_que_entrou_certo(monkeypatch, gravacoes):
    _zerados(monkeypatch, _amazon("927064023"))
    resumo = job.corrigir(_TinyFake({"927064023": _pedido("117.79")}), CUSTOS, job.CANAL_AMAZON, True, 0)

    assert resumo == {"encontrados": 1, "corrigidos": 1, "sem_mudanca": 0, "falhas": 0}
    assert [c[0] for c in gravacoes] == ["itens", "pedido"]
    _, conta, res, extras = gravacoes[1]
    assert conta == "conta_inamorato"
    assert (res.numero_pedido, res.canal, res.data_pedido) == ("927064023", "amazon", "29/12/2026")
    assert (res.receita, res.cmv, res.imposto, res.comissao, res.frete) == (117.79, 53.77, 4.71, 17.67, 19.95)
    assert res.margem_contribuicao == 21.69
    assert res.margem_pct == pytest.approx(18.4, abs=0.05)
    assert extras == {"alertado": False, "valor_venda": 117.79}
    assert gravacoes[0][3] == {"numero_ecommerce": "702-6886461-9589051"}


def test_outro_produto_usa_a_faixa_de_peso_padrao(monkeypatch, gravacoes):
    # Gabarito: 927051890, R$ 204,90 com CMV 95,93, entrou certo com margem 46,59.
    _zerados(monkeypatch, _amazon("927040489"))
    job.corrigir(_TinyFake({"927040489": _pedido("204.90", sku="915238")}), CUSTOS, job.CANAL_AMAZON, True, 0)

    res = gravacoes[1][2]
    assert (res.imposto, res.comissao, res.frete) == (8.20, 30.73, 23.45)
    assert res.margem_contribuicao == pytest.approx(46.59, abs=0.011)


def test_mantem_o_custo_gravado_na_venda(monkeypatch, gravacoes):
    # Caso real: 927015796 foi gravado com CMV 107,99 em 20/12/2026 e o custo do SKU
    # mudou pra 95,93 depois. So a venda estava errada, entao o CMV nao muda.
    _zerados(monkeypatch, _amazon("927015796"))
    monkeypatch.setattr(job, "_custos_da_venda", lambda pedidos: {"927015796": {"915239": 107.99}})
    tiny = _TinyFake({"927015796": _pedido("204.90", sku="915239")})
    job.corrigir(tiny, {"915239": 95.93}, job.CANAL_AMAZON, True, 0)

    res = gravacoes[1][2]
    assert res.cmv == 107.99
    assert res.margem_contribuicao == pytest.approx(34.53, abs=0.011)


def test_custos_da_venda_le_o_custo_unitario_de_cada_item(monkeypatch):
    class _Resposta:
        def raise_for_status(self):
            pass

        def json(self):
            return [
                {"numero_pedido": "926641544", "sku": "A", "quantidade": 2, "cmv": 28.0},
                {"numero_pedido": "927015796", "sku": "915239", "quantidade": 1, "cmv": 107.99},
                {"numero_pedido": "1", "sku": "SEM-CUSTO", "quantidade": 1, "cmv": 0},
            ]

    buscas = []
    monkeypatch.setenv("SUPABASE_URL", "https://exemplo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "chave-de-teste")
    monkeypatch.setattr(job.requests, "get", lambda url, **k: buscas.append(k["params"]) or _Resposta())

    custos = job._custos_da_venda(["926641544", "927015796", "1"])
    assert custos == {"926641544": {"A": 14.0}, "927015796": {"915239": 107.99}}
    assert buscas[0]["conta_tiny"] == "eq.conta_inamorato"
    assert buscas[0]["numero_pedido"] == "in.(926641544,927015796,1)"
    assert job._custos_da_venda([]) == {}


def test_simulacao_nao_grava_nada(monkeypatch, gravacoes, capsys):
    _zerados(monkeypatch, _amazon("927064023"))
    resumo = job.corrigir(_TinyFake({"927064023": _pedido("117.79")}), CUSTOS, job.CANAL_AMAZON, False, 0)

    assert resumo["corrigidos"] == 1
    assert gravacoes == []
    assert "margem 21.69" in capsys.readouterr().out


def test_log_ao_gravar_nao_mostra_valores_nem_numero_da_amazon(monkeypatch, gravacoes, capsys):
    _zerados(monkeypatch, _amazon("927064023"))
    job.corrigir(_TinyFake({"927064023": _pedido("117.79")}), CUSTOS, job.CANAL_AMAZON, True, 0)

    assert capsys.readouterr().out.strip() == "927064023: corrigido"


def test_so_mexe_na_amazon_da_inamorato(monkeypatch, gravacoes):
    _zerados(
        monkeypatch,
        ("261223N55E6TTB", "conta_28849110000141", "shopee_2"),
        ("2000020495338712", "conta_inamorato", "meli_conta_4"),
        _amazon("927064023"),
    )
    tiny = _TinyFake({"927064023": _pedido("117.79")})
    resumo = job.corrigir(tiny, CUSTOS, job.CANAL_AMAZON, True, 0)

    assert tiny.lidos == ["927064023"]
    assert resumo["encontrados"] == 1


def test_cancelado_sem_valor_e_sem_custo_ficam_como_estao(monkeypatch, gravacoes):
    _zerados(monkeypatch, _amazon("1"), _amazon("2"), _amazon("3"))
    tiny = _TinyFake(
        {"1": _pedido("117.79", situacao="Cancelado"), "2": _pedido("0.00"), "3": _pedido("50.00", sku="SEM-CUSTO")}
    )
    resumo = job.corrigir(tiny, CUSTOS, job.CANAL_AMAZON, True, 0)

    assert gravacoes == []
    assert resumo == {"encontrados": 3, "corrigidos": 0, "sem_mudanca": 3, "falhas": 0}


def test_falha_em_um_pedido_nao_para_os_outros(monkeypatch, gravacoes):
    _zerados(monkeypatch, _amazon("1"), _amazon("2"))
    tiny = _TinyFake({"1": TinyApiError("API Bloqueada"), "2": _pedido("117.79")})
    resumo = job.corrigir(tiny, CUSTOS, job.CANAL_AMAZON, True, 0)

    assert resumo == {"encontrados": 2, "corrigidos": 1, "sem_mudanca": 0, "falhas": 1}


def test_falha_nos_itens_nao_grava_o_pedido(monkeypatch, gravacoes):
    # Se o pedido fosse gravado, sairia da busca com os itens ainda zerados.
    def _falha(*a, **k):
        raise supabase_writer.SupabaseError("503")

    monkeypatch.setattr(supabase_writer, "enviar_itens", _falha)
    _zerados(monkeypatch, _amazon("927064023"))
    resumo = job.corrigir(_TinyFake({"927064023": _pedido("117.79")}), CUSTOS, job.CANAL_AMAZON, True, 0)

    assert gravacoes == []
    assert resumo["falhas"] == 1


def test_pausa_entre_as_leituras_do_tiny(monkeypatch, gravacoes):
    pausas = []
    monkeypatch.setattr(job.time, "sleep", pausas.append)
    _zerados(monkeypatch, _amazon("1"), _amazon("2"), _amazon("3"))
    job.corrigir(_TinyFake({n: _pedido("117.79") for n in "123"}), CUSTOS, job.CANAL_AMAZON, False)

    assert pausas == [job.PAUSA_S] * 2


def test_sem_custos_do_supabase_nao_roda(monkeypatch, gravacoes, capsys):
    monkeypatch.setenv(job.TOKEN_ENV, "token-de-teste")
    monkeypatch.setattr(job, "sobrepor_custos_do_dashboard", lambda custos: {})
    monkeypatch.setattr(sys, "argv", ["corrigir_pedidos_sem_valor.py", "--aplicar"])

    assert job.main() == 1
    assert gravacoes == []
    assert "nenhum custo" in capsys.readouterr().out
