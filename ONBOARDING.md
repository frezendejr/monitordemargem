# Onboarding — Monitor de Margem (Grupo Amo)

Monitor quase em tempo real da margem de contribuição das vendas (Mercado Livre, Shopee, Amazon, TikTok) com dashboard Streamlit. Python 3.10+, Supabase como banco, Tiny ERP como fonte de pedidos de alguns canais.

> O README.md descreve a primeira versão (só Tiny) e está defasado. Este arquivo é a referência atual.

## Como os dados fluem

```
Shopee 1/2 ──► shopee_pedidos.py ─┐
ML contas 1-4 ─► ml_pedidos.py ───┼─► margin_engine.calcular_margem ─► supabase_writer ─► Supabase ─► dashboard.py
Amazon, TikTok ─► Tiny (monitor_cloud.processar_conta) ─┘
```

- `monitor_cloud.py` roda 1 ciclo (a cada 5 min, via systemd na VM). Canais com `fonte_pedido: shopee|ml` no `config.yaml` vão direto pela API do marketplace; os demais vêm do Tiny.
- `margin_engine.py` é o coração: `MC = receita − CMV − imposto − comissão − frete − ads`. Para ML e Shopee passamos a receita líquida exata (extrato da API); Amazon usa comissão 15% + tarifa DBA por unidade (`amazon_dba.py`).
- `dashboard.py` (Streamlit) lê o Supabase só com a chave anon (leitura).
- Jobs extras: `estoque_ads_job.py` (alertas de estoque, 2x/dia) e `ads_monitor_job.py` (TACOS/ROAS por campanha, 1x/dia).

## Arquivos principais

| Arquivo | Para quê |
|---|---|
| `margin_engine.py` | Cálculo de margem por pedido/item |
| `amazon_dba.py` | Tabela oficial de tarifa DBA (preço × peso × origem) |
| `ml_client.py`, `shopee_client.py`, `tiny_client.py` | Clientes de API |
| `ml_pedidos.py`, `shopee_pedidos.py` | Sincronização direta de pedidos |
| `minibike_controle.py` | Controle de lançamento do minibike (ritmo, dias de estoque, meta) |
| `supabase_schema_*.sql` | Esquema do banco (rodar no SQL Editor, nunca automatizado) |
| `config.example.yaml` | Modelo do `config.yaml` (percentuais por canal, contas Tiny) |

## Como rodar localmente (sem tocar em produção)

```bash
python -m venv .venv && .venv/Scripts/activate      # Windows
pip install -r requirements.txt
python -m pytest -q                                  # não precisa de credencial
cp config.example.yaml config.yaml                   # ajuste se necessário
streamlit run dashboard.py                           # precisa de SUPABASE_URL + SUPABASE_ANON_KEY
```

- Os testes (`tests/`) não usam rede nem credenciais. Rode antes de qualquer commit.
- Para o dashboard, use **só** `SUPABASE_URL` e `SUPABASE_ANON_KEY` (leitura). Peça ao Junior; ou use um projeto Supabase de teste rodando os `supabase_schema_*.sql`.

## Regras que já deram problema (leia antes de mexer)

1. **Nunca rode o monitor local com credenciais de produção.** Tokens do ML e da Shopee rotacionam a cada refresh; dois processos disputando quebram a autorização das lojas. Também duplicaria pedidos.
2. **`data_pedido` é `DD/MM/YYYY` em horário de Brasília.** O dashboard faz `pd.to_datetime(format="%d/%m/%Y", errors="coerce")` e descarta qualquer outro formato **sem erro** — foi assim que as vendas da Shopee sumiram.
3. **Pedidos antigos reenviados:** marketplaces reenviam pedidos antigos quando o status muda. Os syncs diretos checam duplicata por `numero_ecommerce` e têm data de corte de criação (`CORTE_CRIACAO` no ML, `CORTE_CRIACAO_TS` na Shopee). Não remova.
4. **Segredos:** `.env`, `config.yaml` e `*_tokens_*.json` estão no `.gitignore` e nunca vão para o git. Nunca cole chave em chat, issue ou PR. Nunca copie o `.env` local por cima do da VM (já derrubou produção uma vez).
5. **Migrações SQL** são entregues como arquivo `.sql` e rodadas manualmente no Supabase por quem é dono do projeto.
6. **API do Tiny** bloqueia por excesso de acesso ("API Bloqueada"). Em scripts de varredura use pausa de ~1,2 s entre chamadas.

## Fluxo de trabalho sugerido

1. Branch a partir de `master` → mudança pequena → `pytest` → Pull Request.
2. Mudou regra de margem? Adicione teste em `tests/test_margin_engine.py` com um caso real (número conferido contra o extrato do marketplace).
3. Mudou o dashboard? Rode `streamlit run dashboard.py` e confira a tela antes do PR.
4. Deploy na VM (Oracle) e alterações de `config.yaml` de produção ficam com o Junior.

## Pendências conhecidas / boas primeiras tarefas

- Peso real dos SKUs da Amazon (hoje estimado em faixas) para a tarifa DBA ficar exata.
- Percentuais de TikTok Shop ainda não preenchidos.
- Relatório de calçados parados (precisa do saldo de estoque do Tiny).
- Alertas por e-mail (SMTP) nunca foram configurados.
