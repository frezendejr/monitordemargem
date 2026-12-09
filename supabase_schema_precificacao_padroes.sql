-- Padroes da aba "Calculadora de precos" (imposto, Ads, outros custos,
-- embalagem, etiquetas e arredondamento), um registro por marketplace.
-- O time edita na tela e clica em "Salvar como padrao"; o valor passa a
-- valer para todos, em qualquer sessao, ate ser alterado de novo.
--
-- RLS permissiva igual a margin_monitor_metas: sao so parametros de negocio
-- (percentuais e centavos), baixo risco, e o dashboard so tem a chave anon.

create table if not exists public.margin_monitor_precificacao_padroes (
  marketplace text primary key,  -- chave de precificacao.MARKETPLACES, ex: 'temu'
  imposto_pct numeric not null check (imposto_pct >= 0 and imposto_pct < 100),
  ads_pct numeric not null check (ads_pct >= 0 and ads_pct < 100),
  outros_pct numeric not null default 0 check (outros_pct >= 0 and outros_pct < 100),
  embalagem numeric not null default 0 check (embalagem >= 0),
  etiquetas numeric not null default 0 check (etiquetas >= 0),
  arredondar text not null default '99' check (arredondar in ('0', '90', '99')),
  atualizado_em timestamptz not null default now()
);

alter table public.margin_monitor_precificacao_padroes enable row level security;

create policy "precif_padroes_select_anon" on public.margin_monitor_precificacao_padroes
  for select using (true);

create policy "precif_padroes_insert_anon" on public.margin_monitor_precificacao_padroes
  for insert with check (true);

create policy "precif_padroes_update_anon" on public.margin_monitor_precificacao_padroes
  for update using (true);
