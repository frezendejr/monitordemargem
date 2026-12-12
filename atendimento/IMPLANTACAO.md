# Agente de atendimento: como colocar no ar

Duas peças, em lugares diferentes:

| Peça | Onde roda | O que faz |
|---|---|---|
| **Robô** (`python -m atendimento.agente`) | VM da Oracle, junto do monitor de margem | A cada 60 s coleta mensagens, pede a análise ao Claude, envia as aprovadas, avisa a equipe |
| **Painel** (`painel_atendimento.py`) | Streamlit Cloud (segundo app) | A equipe entra com usuário e senha, revisa e aprova. Só aprova: quem envia é o robô |

O painel nunca fala com Shopee ou Mercado Livre. Os tokens dos marketplaces ficam só na VM.

Tudo começa em modo "revisar": nada é enviado sem uma pessoa aprovar, até cada categoria provar acerto (20 revisões, 90% sem edição).

## 1. Banco (já feito)

Os dois arquivos SQL já foram aplicados no Supabase: `supabase_schema_atendimento.sql` e `supabase_atendimento_status_aprovada.sql`.

## 2. Robô na VM

Os caminhos abaixo são exemplos. Use os mesmos do monitor de margem.

```bash
cd ~/margin-monitor
git pull
./.venv/bin/pip install -r requirements-atendimento.txt
```

Acrescente ao `.env` **da VM** (nunca copie o `.env` do seu computador):

```
ANTHROPIC_API_KEY=...            # só aqui, nunca no chat nem no Streamlit
SHOPEE_ATIVO=1
ML_ATIVO=1
ML_AGENT_USER_ID=                # só se houver mensagens mediadas do ML (ver abaixo)
PAINEL_URL=https://<seu-painel>.streamlit.app
```

Os demais itens (`MODELO`, `INTERVALO_SEGUNDOS`, `MIN_REVISOES`, `TAXA_APROVACAO`, `CONFIANCA_MINIMA`, `MAX_POR_CICLO`) têm padrão e estão comentados no `.env.example`. O `config.yaml` e os arquivos de token já estão na VM por causa do monitor.

Serviço systemd (`/etc/systemd/system/atendimento.service`), ajustando `User` e caminhos:

```ini
[Unit]
Description=Agente de atendimento (Shopee e Mercado Livre)
After=network-online.target
Wants=network-online.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/margin-monitor
ExecStart=/home/ubuntu/margin-monitor/.venv/bin/python -m atendimento.agente
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now atendimento
journalctl -u atendimento -f     # acompanhar
```

Antes de ligar o serviço, rode `python -m atendimento.agente --uma-vez` e confira o log. Para desligar um canal sem mexer no outro, ponha `SHOPEE_ATIVO=0` ou `ML_ATIVO=0` e reinicie.

## 3. Painel no Streamlit Cloud

1. Crie um **segundo app** apontando para este repositório, arquivo principal `painel_atendimento.py`. O dashboard de margem continua como está.
2. Em *Secrets* do novo app:
   ```toml
   SUPABASE_URL = "https://<projeto>.supabase.co"
   SUPABASE_SERVICE_ROLE_KEY = "<chave service role>"
   ```
   A chave service role dá acesso total ao banco. Ela fica só nos Secrets deste app e na VM. Não use no dashboard de margem.
3. Deixe o repositório **privado** (o código do painel está nele) e o app do painel restrito a quem tiver o link.
4. Copie a URL do app para `PAINEL_URL` no `.env` da VM (é o link que vai no aviso de celular).

## 4. Usuários da equipe

Cada pessoa tem usuário e senha próprios. A senha é pedida no terminal (não aparece na tela) e guardada só como hash. Rode no seu computador ou na VM, com o `.env` que tem `SUPABASE_URL` e `SUPABASE_SERVICE_ROLE_KEY`:

```powershell
python criar_usuario_atendimento.py maria "Maria Silva" --telefone "(11) 91234-5678"
python criar_usuario_atendimento.py --listar
python criar_usuario_atendimento.py maria --desativar
```

Rodar de novo para o mesmo usuário troca a senha. Depois de 5 senhas erradas seguidas o login fica bloqueado por 15 minutos.

## 5. Aviso no celular

Quando há mensagem esperando aprovação, quem tem telefone e aviso ligado recebe um WhatsApp com **só a quantidade e o link do painel**, nunca texto de cliente. Cada mensagem é avisada uma vez.

Usa o mesmo provedor dos alertas de margem (`alertas.whatsapp.provider` no `config.yaml`). Para usar outro só para o atendimento, defina `AVISO_WHATSAPP_PROVIDER` (`zapi`, `meta` ou `callmebot`).

Com **CallMeBot**, cada número precisa ser ativado uma vez pela própria pessoa (mensagem para o bot deles) e a chave dela vai no `.env` da VM como `CALLMEBOT_APIKEY_<numero>`, com o número em dígitos e com 55. Sem a chave, o aviso daquele número falha e fica registrado no log (os outros números continuam recebendo).

Se ninguém tiver telefone cadastrado, o robô só registra um aviso no log e a fila continua funcionando no painel.

## 6. Primeiro dia

1. Rode `python -m atendimento.cerebro "tem no 36?" --canal shopee` e confira que a resposta vem em português, sem emoji e sem link. Faz uma chamada real e gasta centavos.
2. Edite `atendimento/regras.md`, seção "Notas sobre produtos", com o que o agente precisa saber da loja.
3. Entre no painel, aprove ou corrija. Cada aprovação vira exemplo para as próximas respostas.
4. Acompanhe em *Treino*. Uma categoria só passa a responder sozinha depois de 20 revisões com 90% ou mais sem edição. "Outro" nunca passa. Dá para voltar uma categoria para "revisar" a qualquer momento.

## O que ainda não foi confirmado numa conta real

Os nomes de campos da API de mensagens do Mercado Livre e do chat da Shopee foram escritos a partir da documentação e ainda não foram conferidos com dados reais. O passo 7 (comando de teste de conexão, que só lista mensagens sem enviar nada) serve para confirmar isso e as permissões dos apps. Enquanto isso não for feito, não ligue os canais em produção.
