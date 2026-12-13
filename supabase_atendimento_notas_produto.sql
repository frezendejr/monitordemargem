-- Notas da equipe sobre um anuncio (ex.: "material: couro legitimo"). O agente usa nas proximas perguntas do mesmo anuncio.
-- Rode no SQL Editor do Supabase (projeto rohkbgywmskllgxufmyp). Pode rodar mais de uma vez.
create table if not exists atendimento_notas_produto (
    id bigint generated always as identity primary key,
    item_id text not null,
    nota text not null,
    criado_por text,
    criado_em timestamptz not null default now()
);
create index if not exists atendimento_notas_produto_item on atendimento_notas_produto (item_id);
alter table atendimento_notas_produto enable row level security;
