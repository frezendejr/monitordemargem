import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from precificacao import (
    MARKETPLACES,
    Entrada,
    ErroPrecificacao,
    calcular,
    cenario,
    detalhar,
    num,
    resumo_whatsapp,
    status_simulacao,
)

# Spec: compra 32,00 + embalagem 1,50 + etiqueta 0,30
CUSTO = 33.80


def entrada(**kw) -> Entrada:
    base = dict(custo=CUSTO, imposto_pct=9, ads_pct=8, outros_pct=0, modo_lucro="pct", lucro=20, arredondar="0")
    base.update(kw)
    return Entrada(**base)


@pytest.mark.parametrize(
    "ads, arred, esperado",
    [(0, "0", 47.61), (5, "0", 51.21), (8, "0", 53.65), (8, "90", 53.90), (8, "99", 53.99)],
)
def test_preco_pelo_lucro_em_percentual(ads, arred, esperado):
    assert calcular(entrada(ads_pct=ads, arredondar=arred)).preco == pytest.approx(esperado, abs=0.005)


def test_preco_pelo_lucro_em_reais():
    assert calcular(entrada(modo_lucro="brl", lucro=10)).preco == pytest.approx(52.77, abs=0.005)


def test_lucro_do_preco_calculado_bate_com_a_meta():
    r = calcular(entrada())
    assert r.margem == pytest.approx(0.20, abs=0.005)
    assert r.preco_minimo == pytest.approx(33.80 / 0.83)
    assert r.markup == pytest.approx(53.65 / 33.80, abs=0.001)


def test_custo_vazio_e_soma_impossivel():
    with pytest.raises(ErroPrecificacao) as e:
        calcular(entrada(custo=0))
    assert e.value.codigo == "custo"
    with pytest.raises(ErroPrecificacao) as e:
        calcular(entrada(lucro=85))
    assert e.value.codigo == "soma"
    with pytest.raises(ErroPrecificacao) as e:
        calcular(entrada(imposto_pct=60, ads_pct=40))
    assert e.value.codigo == "soma"


@pytest.mark.parametrize("texto, esperado", [("1.234,56", 1234.56), ("1234.56", 1234.56), ("1.234", 1234.0), ("R$ 10", 10.0), ("9%", 9.0), ("", 0.0), ("abc", 0.0)])
def test_num_aceita_formatos_brasileiros(texto, esperado):
    assert num(texto) == esperado


def test_simulacao_abaixo_do_lucro_desejado():
    e = entrada()
    simulado = detalhar(44.90, e)
    assert simulado.lucro == pytest.approx(3.47, abs=0.005)
    assert status_simulacao(simulado, calcular(e)) == "abaixo"
    assert status_simulacao(detalhar(30.0, e), calcular(e)) == "prejuizo"
    assert status_simulacao(detalhar(60.0, e), calcular(e)) == "ok"


def test_cenario_de_margem_e_impossivel_quando_nao_cabe():
    e = entrada()
    assert cenario(0.0, e).lucro == pytest.approx(0, abs=0.01)
    assert cenario(0.30, e).margem == pytest.approx(0.30, abs=0.005)
    assert cenario(0.85, e) is None


def test_comissao_e_tarifa_fixa_entram_no_preco_de_outro_marketplace():
    # motor generico: 15% de comissao + R$ 10 fixos, sem Ads, imposto 4%
    e = entrada(custo=50, imposto_pct=4, ads_pct=0, comissao_pct=15, tarifa_fixa=10, lucro=20)
    r = calcular(e)
    assert r.preco == pytest.approx(60 / (1 - 0.04 - 0.15 - 0.20), abs=0.005)
    assert r.margem == pytest.approx(0.20, abs=0.005)
    assert r.comissao == pytest.approx(r.preco * 0.15)


def test_resumo_whatsapp_da_temu():
    mkt = MARKETPLACES["temu"]
    e = entrada()
    texto = resumo_whatsapp("Mini bike", mkt, e, calcular(e))
    assert texto.splitlines()[0] == "*Precificação Temu: Mini bike*"
    assert "Impostos (9%): R$ 4,83" in texto
    assert "Ads e campanhas (8%): R$ 4,29" in texto
    assert "Outros custos" not in texto and "Comissão" not in texto
    assert "*Preço base para cadastrar: R$ 53,65*" in texto
    assert texto.endswith("repasse em D+7 após a entrega.")


def test_padroes_efetivos_sem_salvo_usa_padrao_do_codigo():
    from precificacao import MARKETPLACES, padroes_efetivos

    p = padroes_efetivos(MARKETPLACES["temu"], None)
    assert p == {"imp": 9.0, "ads": 8.0, "ext": 0.0, "emb": 1.5, "etq": 0.3, "arr": "99"}


def test_padroes_efetivos_salvo_sobrescreve_e_invalido_cai_no_padrao():
    from precificacao import MARKETPLACES, padroes_efetivos

    salvo = {"imposto_pct": 9.5, "ads_pct": "abc", "embalagem": None, "etiquetas": -1, "outros_pct": 2, "arredondar": "90"}
    p = padroes_efetivos(MARKETPLACES["temu"], salvo)
    assert p["imp"] == 9.5 and p["ext"] == 2.0 and p["arr"] == "90"
    assert p["ads"] == 8.0 and p["emb"] == 1.5 and p["etq"] == 0.3  # invalidos -> padrao
    assert padroes_efetivos(MARKETPLACES["temu"], {"arredondar": "77"})["arr"] == "99"
