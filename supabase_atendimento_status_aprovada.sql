-- Migracao: novo status 'aprovada' em atendimento_mensagens.
--
-- O painel (Streamlit Cloud) so APROVA a resposta; quem envia e o robo na VM da Oracle, que e o
-- unico lugar com os tokens do Mercado Livre e da Shopee. 'aprovada' = aprovada no painel, esperando
-- o robo enviar. Depois do envio vira 'enviada' (ou 'erro').
--
-- Seguro de rodar: so troca a regra de validacao da coluna status. Nao mexe em nenhum dado.
-- Colar no SQL Editor do Supabase (rohkbgywmskllgxufmyp).

alter table public.atendimento_mensagens
  drop constraint if exists atendimento_mensagens_status_check;

alter table public.atendimento_mensagens
  add constraint atendimento_mensagens_status_check
  check (status in ('pendente', 'aprovada', 'enviada', 'enviada_auto', 'descartada', 'erro'));
