-- Agente de atendimento (Shopee + Mercado Livre): fila de mensagens, exemplos
-- de treino, modo por categoria (revisar | auto) e usuarios do painel.
--
-- Guarda texto e dados de CLIENTES, entao NENHUMA policy de proposito: RLS
-- habilitada sem policy = so a chave service role (robo na VM e painel) le e
-- escreve; a chave anon do dashboard publico nao enxerga nada daqui.
--
-- Colar no SQL Editor do Supabase (rohkbgywmskllgxufmyp).

create table if not exists public.atendimento_mensagens (
  id bigserial primary key,
  canal text not null check (canal in ('shopee', 'ml_pergunta', 'ml_mensagem')),
  conta text not null,                 -- ex.: meli_conta_2, shopee_1
  ref_externa text not null,           -- conversa / pergunta / pack no canal
  ultima_msg_id text not null,         -- id da ultima mensagem do cliente
  destinatario text,                   -- id de quem recebe a resposta
  contexto jsonb not null default '{}'::jsonb,
  texto_cliente text not null,
  categoria text,                      -- categoria final (a que o humano deixou)
  categoria_sugerida text,             -- categoria que o Claude escolheu
  confianca numeric,
  rascunho text,
  nota_interna text,
  resposta_final text,
  status text not null default 'pendente'
    check (status in ('pendente', 'aprovada', 'enviada', 'enviada_auto', 'descartada', 'erro')),
  editada boolean not null default false,
  erro text,
  notificada_em timestamptz,           -- quando o funcionario foi avisado no celular
  criado_em timestamptz not null default now(),
  resolvido_em timestamptz,
  unique (canal, conta, ultima_msg_id)
);

create index if not exists atendimento_mensagens_status_idx
  on public.atendimento_mensagens (status, criado_em);

create table if not exists public.atendimento_exemplos (
  id bigserial primary key,
  categoria text not null,
  canal text check (canal in ('shopee', 'ml')),  -- null = vale para qualquer canal
  pergunta text not null,
  resposta text not null,
  origem text not null check (origem in ('seed', 'aprovado', 'editado')),
  criado_em timestamptz not null default now()
);

create index if not exists atendimento_exemplos_cat_idx
  on public.atendimento_exemplos (categoria, origem, criado_em desc);

create table if not exists public.atendimento_modos (
  categoria text primary key,
  modo text not null default 'revisar' check (modo in ('revisar', 'auto')),
  atualizado_em timestamptz not null default now(),
  -- "outro" nunca pode ser promovida
  check (categoria <> 'outro' or modo = 'revisar')
);

-- Funcionarios que acessam o painel. A senha NUNCA fica aqui em texto: so o
-- hash (PBKDF2), gerado pelo script criar_usuario_atendimento.py.
create table if not exists public.atendimento_usuarios (
  usuario text primary key,
  nome text not null,
  senha_hash text not null,
  telefone text,                       -- WhatsApp que recebe o aviso (so digitos, com 55)
  avisar boolean not null default true,
  ativo boolean not null default true,
  criado_em timestamptz not null default now()
);

alter table public.atendimento_mensagens enable row level security;
alter table public.atendimento_exemplos enable row level security;
alter table public.atendimento_modos enable row level security;
alter table public.atendimento_usuarios enable row level security;
