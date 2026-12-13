-- Acessos por usuario: quem entra no atendimento, quem entra no monitor de margem e quem administra usuarios.
-- Rode no SQL Editor do Supabase (projeto rohkbgywmskllgxufmyp). Pode rodar mais de uma vez.
alter table atendimento_usuarios add column if not exists acesso_atendimento boolean not null default true;
alter table atendimento_usuarios add column if not exists acesso_monitor boolean not null default false;
alter table atendimento_usuarios add column if not exists admin boolean not null default false;
