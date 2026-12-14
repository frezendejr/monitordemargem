-- Marca "a pessoa ainda usa a senha provisoria": enquanto estiver true, o monitor e o atendimento so mostram a tela
-- "Crie a sua senha". Rode no SQL Editor do Supabase (projeto rohkbgywmskllgxufmyp). Pode rodar mais de uma vez.
alter table atendimento_usuarios add column if not exists trocar_senha boolean not null default false;
