-- Saude da conta de cada loja nos marketplaces (retrato mais recente de cada conta).
-- Escrita pelo robo de atendimento (service role) a cada 30 min; lida pela aba "Saude das contas" do monitor.
--   Mercado Livre: reputacao (cor) e taxas.   Shopee: Vendedor Indicado + desempenho da loja.

create table if not exists margin_monitor_saude_contas (
    id bigint generated always as identity primary key,
    marketplace text not null check (marketplace in ('mercado_livre', 'shopee')),
    conta text not null,
    nivel text not null check (nivel in ('ok', 'atencao', 'falhou', 'sem_dados')),
    reputacao text,
    resumo text,
    metricas jsonb not null default '[]'::jsonb,
    atualizado_em timestamptz not null default now(),
    unique (marketplace, conta)
);

comment on table margin_monitor_saude_contas is 'Retrato mais recente da saude de cada conta de marketplace (reputacao ML, Vendedor Indicado Shopee)';

alter table margin_monitor_saude_contas enable row level security;

create policy "saude_contas_select" on margin_monitor_saude_contas for select to anon using (true);
