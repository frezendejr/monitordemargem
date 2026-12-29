"""Corrige no Supabase os pedidos da Amazon que o monitor gravou com venda R$ 0,00,
sem depender da VM.

Por que existe: o Tiny as vezes importa o pedido da Amazon antes de o preco chegar
(ver tiny_client.pedido_sem_valor). A correcao definitiva e
monitor_cloud.recalcular_pedidos_sem_valor, mas ela so vale depois que a VM for
atualizada. Este script faz a mesma conta pelo GitHub Actions
(.github/workflows/corrigir_pedidos_sem_valor.yml).

So usa o Tiny (conta_inamorato, leitura) e o Supabase. Nao chama Mercado Livre nem
Shopee, entao nao mexe nos tokens que a VM renova. Nao manda WhatsApp nem e-mail.

A configuracao da Amazon fica aqui (CANAL_AMAZON) porque o secret CONFIG_YAML do
GitHub e de setembro, anterior a tarifa DBA. Se imposto, comissao ou DBA mudarem no
config.yaml da VM, mudar aqui tambem.

Corrige so a venda (e imposto, comissao, frete e margem, que dependem dela). O CMV
continua com o custo que o monitor gravou na hora da venda: custo mudado depois no
dashboard so vale pros pedidos novos - pra recalcular os antigos com o custo de hoje
existe o recalcular_margens.py.

Sem --aplicar so mostra o que mudaria. Rodar de novo nao duplica nada: pedido
corrigido deixa de ter receita 0 e sai da busca.

O repositorio e publico, entao o log do Actions tambem e: aqui nao se imprime dado
de cliente, e os valores so aparecem na simulacao.

Uso: python corrigir_pedidos_sem_valor.py [--imposto 4.0] [--aplicar]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

import supabase_writer
from custo_planilha import sobrepor_custos_do_dashboard
from monitor_cloud import JANELA_RECALCULO_SEM_VALOR, _calcular_pedido_tiny, _pedidos_gravados_sem_valor
from tiny_client import TinyApiError, TinyClient, pedido_sem_valor

CONTA = "conta_inamorato"
CANAL = "amazon"
TOKEN_ENV = "TINY_API_TOKEN_INAMORATO"

# A API do Tiny bloqueia por excesso de acesso - ver "Regras" no ONBOARDING.md.
PAUSA_S = 1.5

# Mesmos valores que a VM aplica hoje nos pedidos da Amazon.
CANAL_AMAZON = {
    "imposto_pct": 4.0,
    "ads_pct": 0.0,
    "comissao_pct": 15.0,
    "frete_pct": 0.0,
    "dba": {
        "origem": "interior_sul_sudeste",
        "faixa_padrao": "1-2kg",
        "faixas_por_sku": [{"padrao": "minibike|pj198", "faixa": "2-3kg"}],
    },
}


def _custos_da_venda(pedidos: list[str]) -> dict[str, dict[str, float]]:
    """{pedido: {sku: custo unitario}} como o monitor gravou na hora da venda."""
    if not pedidos:
        return {}
    url = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    resp = requests.get(
        f"{url}/rest/v1/margin_monitor_itens",
        params={
            "select": "numero_pedido,sku,quantidade,cmv",
            "conta_tiny": f"eq.{CONTA}",
            "numero_pedido": f"in.({','.join(pedidos)})",
        },
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        timeout=20,
    )
    resp.raise_for_status()

    custos: dict[str, dict[str, float]] = {}
    for linha in resp.json():
        quantidade = float(linha["quantidade"] or 0)
        cmv = float(linha["cmv"] or 0)
        if quantidade and cmv:
            custos.setdefault(str(linha["numero_pedido"]), {})[linha["sku"]] = cmv / quantidade
    return custos


def corrigir(cliente, custos: dict, canal_config: dict, aplicar: bool, pausa_s: float = PAUSA_S) -> dict:
    """Rele no Tiny cada pedido da Amazon gravado com receita 0 e, se o valor ja
    chegou, recalcula e (com aplicar) regrava. Devolve o resumo da rodada."""
    desde = datetime.now(timezone.utc) - JANELA_RECALCULO_SEM_VALOR
    pedidos = [
        str(linha["numero_pedido"])
        for linha in _pedidos_gravados_sem_valor(desde)
        if linha["conta_tiny"] == CONTA and linha["canal"] == CANAL
    ]
    custos_da_venda = _custos_da_venda(pedidos)
    resumo = {"encontrados": len(pedidos), "corrigidos": 0, "sem_mudanca": 0, "falhas": 0}

    for i, id_tiny in enumerate(pedidos):
        if i:
            time.sleep(pausa_s)

        try:
            pedido = cliente.obter_pedido_completo(id_tiny)
        except (TinyApiError, requests.RequestException, ValueError) as erro:
            print(f"{id_tiny}: falha ao ler no Tiny ({type(erro).__name__}) - fica pra proxima rodada")
            resumo["falhas"] += 1
            continue

        if pedido.get("situacao") == "Cancelado":
            print(f"{id_tiny}: cancelado no Tiny - nao mexe")
            resumo["sem_mudanca"] += 1
            continue

        # Custo da venda; o de hoje so entra se a venda foi gravada sem custo.
        itens = cliente.montar_itens(pedido, {**custos, **custos_da_venda.get(id_tiny, {})})
        if pedido_sem_valor(pedido, itens):
            print(f"{id_tiny}: continua sem valor no Tiny - nao mexe")
            resumo["sem_mudanca"] += 1
            continue

        resultado, valor_venda, _ = _calcular_pedido_tiny(id_tiny, pedido, CANAL, canal_config, itens, {})
        if resultado.custo_ausente:
            # Sem custo a margem sairia alta demais - melhor deixar como esta.
            print(f"{id_tiny}: SKU sem custo cadastrado - nao mexe")
            resumo["sem_mudanca"] += 1
            continue

        if not aplicar:
            print(
                f"{id_tiny}: venda {resultado.receita:.2f} | CMV {resultado.cmv:.2f} | "
                f"imposto {resultado.imposto:.2f} | comissao {resultado.comissao:.2f} | "
                f"frete {resultado.frete:.2f} | margem {resultado.margem_contribuicao:.2f}"
            )
            resumo["corrigidos"] += 1
            continue

        try:
            # Itens primeiro: se falhar no meio, o pedido continua com receita 0 e
            # volta na proxima rodada.
            supabase_writer.enviar_itens(CONTA, resultado, numero_ecommerce=pedido.get("numero_ecommerce"))
            supabase_writer.enviar_pedido(
                CONTA, resultado, alertado=resultado.margem_contribuicao < 0, valor_venda=valor_venda
            )
        except (supabase_writer.SupabaseError, requests.RequestException) as erro:
            print(f"{id_tiny}: falha ao gravar ({type(erro).__name__}) - fica pra proxima rodada")
            resumo["falhas"] += 1
            continue

        print(f"{id_tiny}: corrigido")
        resumo["corrigidos"] += 1

    return resumo


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Corrige pedidos da Amazon gravados com venda R$ 0,00")
    parser.add_argument(
        "--imposto", type=float, default=CANAL_AMAZON["imposto_pct"], help="aliquota em %% sobre o valor da venda"
    )
    parser.add_argument("--aplicar", action="store_true", help="grava no Supabase (sem isso so simula)")
    args = parser.parse_args()

    if not 0 <= args.imposto <= 30:
        parser.error("--imposto fora do esperado (0 a 30)")

    token = os.environ.get(TOKEN_ENV)
    if not token:
        print(f"ERRO: variavel {TOKEN_ENV} vazia")
        return 1

    custos = sobrepor_custos_do_dashboard({})
    if not custos:
        print("ERRO: nenhum custo veio do Supabase - nao da pra calcular a margem")
        return 1

    resumo = corrigir(TinyClient(token), custos, dict(CANAL_AMAZON, imposto_pct=args.imposto), args.aplicar)

    print(
        f"{'GRAVADO' if args.aplicar else 'SIMULACAO (nada foi gravado)'}: {resumo['encontrados']} pedido(s) com venda "
        f"zerada | {resumo['corrigidos']} {'corrigido(s)' if args.aplicar else 'seriam corrigidos'} | "
        f"{resumo['sem_mudanca']} sem mudanca | {resumo['falhas']} falha(s)"
    )
    return 1 if resumo["falhas"] else 0


if __name__ == "__main__":
    sys.exit(main())
