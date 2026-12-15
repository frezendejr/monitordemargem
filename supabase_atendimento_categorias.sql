-- Assuntos (categorias) criados pela equipe no painel de atendimento.
-- Os assuntos fixos continuam no codigo; estes se somam a eles. Rodar uma vez no SQL Editor.

create table if not exists public.atendimento_categorias (
  categoria text primary key,                 -- codigo (letras minusculas, numeros e _)
  rotulo text not null,                       -- nome mostrado no painel
  criado_por text,
  criado_em timestamptz not null default now()
);

alter table public.atendimento_categorias enable row level security;  -- sem policy anon: so o robo/painel (service role) acessam
