import types

import pytest

from atendimento.canais.base import Coleta, Entrada, ErroEnvio
from atendimento.cerebro import Analise, Cerebro, ErroCerebro
from atendimento.ciclo import executar_ciclo, registrar_exemplo
from atendimento.config import Config
from atendimento.decisao import decidir
from atendimento.fila import listar_fila, ordenar_fila
from atendimento.promocao import avaliar_promocoes
from atendimento.repositorio import RepoMemoria


CATEGORIAS_MENOS_SEM_CONTEUDO = [c for c in __import__('atendimento.modelos', fromlist=['x']).CATEGORIAS if c != 'sem_conteudo']


def cfg(**env):
    return Config.do_ambiente({"MIN_REVISOES": "20", **env})


def ok(categoria="pre_venda_numeracao", conf=0.95, resposta="Olá, tudo bem? Temos do 34 ao 40.", nota="", falhas=()):
    return Analise(categoria, resposta, conf, nota, tuple(falhas))


def entrada(n=1, canal="shopee", conta="shopee_1", texto="tem 36?"):
    return Entrada(canal, conta, f"R{n}", f"M{n}", f"D{n}", texto, {"produto": "Bota"})


class CerebroFalso:
    def __init__(self, analise=None, erro=None):
        self.analise, self.erro, self.chamadas = analise or ok(), erro, []

    def analisar(self, canal, contexto, texto):
        self.chamadas.append((canal, texto))
        if self.erro:
            raise self.erro
        return self.analise


class CanaisFalso:
    def __init__(self, entradas=(), erros=(), falha_envio=None):
        self.entradas, self.erros, self.falha_envio = list(entradas), list(erros), falha_envio
        self.enviadas = []

    def coletar(self):
        return Coleta(list(self.entradas), list(self.erros))

    def enviar(self, msg, texto):
        if self.falha_envio:
            raise ErroEnvio(self.falha_envio)
        self.enviadas.append((msg["canal"], msg["ref_externa"], texto))


def rodar(repo, canais, cerebro, config=None, notificador=None):
    return executar_ciclo(config or cfg(), repo, canais, cerebro, notificador)


def modo_auto(repo, categoria="pre_venda_numeracao"):
    repo.definir_modo(categoria, "auto")


# ================================================================= dedupe

def test_mensagem_repetida_nao_e_reprocessada_nem_gasta_chamada_ao_claude():
    repo, cer = RepoMemoria(), CerebroFalso()
    canais = CanaisFalso([entrada(1)])
    r1 = rodar(repo, canais, cer)
    r2 = rodar(repo, canais, cer)  # a coleta devolve a mesma mensagem de novo
    assert (r1.novas, r2.novas) == (1, 0) and len(cer.chamadas) == 1 and len(repo.listar_mensagens()) == 1


# ================================================================= revisar x auto

def test_modo_revisar_nunca_envia_sozinho_mesmo_com_confianca_maxima():
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    r = rodar(repo, canais, CerebroFalso(ok(conf=1.0)))
    (m,) = repo.listar_mensagens()
    assert canais.enviadas == [] and m["status"] == "pendente" and r.para_revisar == 1
    assert "categoria ainda em modo revisar" in m["contexto"]["agente"]["motivos"]


def test_modo_auto_com_tudo_certo_envia_e_grava():
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    modo_auto(repo)
    r = rodar(repo, canais, CerebroFalso(ok(conf=0.8)))  # 0.8 exato ja vale
    (m,) = repo.listar_mensagens()
    assert canais.enviadas == [("shopee", "R1", "Olá, tudo bem? Temos do 34 ao 40.")]
    assert (m["status"], m["resposta_final"], r.enviadas_auto) == ("enviada_auto", ok().resposta, 1) and m["resolvido_em"]


@pytest.mark.parametrize("resposta", [
    "Sai por R$ 59,90.", "Veja em https://amo.com.br/x", "Me chame no WhatsApp.", "A culpa foi nossa.",
])
def test_preco_link_whatsapp_ou_culpa_vao_para_fila_mesmo_em_auto(resposta):
    from atendimento.checagens import checar
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    modo_auto(repo)
    rodar(repo, canais, CerebroFalso(ok(conf=0.99, resposta=resposta, falhas=checar(resposta, "shopee"))))
    (m,) = repo.listar_mensagens()
    assert canais.enviadas == [] and m["status"] == "pendente"
    assert any(x.startswith("checagem:") for x in m["contexto"]["agente"]["motivos"])


def test_confianca_baixa_ou_nota_interna_vao_para_fila_em_auto():
    repo, canais = RepoMemoria(), CanaisFalso([entrada(1), entrada(2)])
    modo_auto(repo)
    cer = CerebroFalso()
    cer.analise = ok(conf=0.79)
    rodar(repo, canais, cer)
    cer.analise = ok(conf=0.99, nota="cliente parece irritado")
    rodar(repo, canais, cer)
    assert canais.enviadas == [] and [m["status"] for m in repo.listar_mensagens()] == ["pendente", "pendente"]


def test_categoria_outro_nunca_vai_sozinha():
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    rodar(repo, canais, CerebroFalso(ok("outro", conf=1.0)))
    assert canais.enviadas == [] and "categoria" in repo.listar_mensagens()[0]["contexto"]["agente"]["motivos"][0]


def test_decidir_lista_todos_os_motivos():
    d = decidir(ok("outro", conf=0.1, nota="x", falhas=["preco"], resposta=""), "revisar", cfg())
    assert not d.enviar_sozinho and len(d.motivos) == 4


def test_modo_e_da_categoria_que_o_claude_escolheu():
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    modo_auto(repo, "agradecimento")  # outra categoria em auto nao libera esta
    rodar(repo, canais, CerebroFalso(ok("pre_venda_numeracao")))
    assert canais.enviadas == []


# ================================================================= falhas

def test_falha_no_envio_automatico_vira_erro_no_topo_da_fila():
    repo = RepoMemoria()
    repo.inserir_mensagem({"canal": "shopee", "conta": "s", "ref_externa": "a", "ultima_msg_id": "velha", "texto_cliente": "x"})
    modo_auto(repo)
    r = rodar(repo, CanaisFalso([entrada()], falha_envio="error_server"), CerebroFalso())
    erro = next(m for m in repo.listar_mensagens() if m["ultima_msg_id"] == "M1")
    assert (erro["status"], r.erros_envio) == ("erro", 1) and "error_server" in erro["erro"]
    fila = listar_fila(repo)
    assert [m["status"] for m in fila] == ["erro", "pendente"]  # erro na frente, mesmo sendo mais nova


def test_ordem_da_fila_erros_primeiro_depois_pendentes_mais_antigas():
    ms = [{"id": 3, "status": "pendente", "criado_em": "2026-01-03"}, {"id": 1, "status": "pendente", "criado_em": "2026-01-01"},
          {"id": 4, "status": "erro", "criado_em": "2026-01-04"}, {"id": 2, "status": "erro", "criado_em": "2026-01-02"},
          {"id": 5, "status": "enviada", "criado_em": "2026-01-01"}]
    assert [m["id"] for m in ordenar_fila(ms)] == [2, 4, 1, 3]


def test_claude_fora_do_ar_nao_grava_e_tenta_de_novo_no_proximo_ciclo():
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    r1 = rodar(repo, canais, CerebroFalso(erro=ErroCerebro("sem rede")))
    assert (r1.falhas_cerebro, repo.listar_mensagens()) == (1, [])
    r2 = rodar(repo, canais, CerebroFalso())
    assert r2.novas == 1


def test_limite_por_ciclo_adia_o_resto_sem_perder():
    repo, cer = RepoMemoria(), CerebroFalso()
    canais = CanaisFalso([entrada(i) for i in range(1, 6)])
    r1 = rodar(repo, canais, cer, cfg(MAX_POR_CICLO="2"))
    assert (r1.novas, r1.adiadas, len(cer.chamadas)) == (2, 3, 2)
    r2 = rodar(repo, canais, cer, cfg(MAX_POR_CICLO="2"))
    r3 = rodar(repo, canais, cer, cfg(MAX_POR_CICLO="2"))
    assert (r2.novas, r3.novas, len(repo.listar_mensagens())) == (2, 1, 5)


def test_erro_de_coleta_aparece_no_resumo_e_o_resto_segue():
    r = rodar(RepoMemoria(), CanaisFalso([entrada()], erros=["ML meli_conta_2: 401"]), CerebroFalso())
    assert r.erros_coleta == ["ML meli_conta_2: 401"] and r.novas == 1


# ================================================================= aprovadas pelo painel

def aprovada(repo, editada=False, categoria="pre_venda_numeracao", canal="shopee", texto="tem 36?", final="Temos sim."):
    i = repo.inserir_mensagem({"canal": canal, "conta": "shopee_1", "ref_externa": "R", "ultima_msg_id": f"A{len(repo.mensagens)}",
                               "destinatario": "D", "texto_cliente": texto, "categoria": categoria,
                               "categoria_sugerida": "pre_venda_numeracao"})
    repo.atualizar_mensagem(i, status="aprovada", resposta_final=final, editada=editada)
    return i


def test_aprovada_e_enviada_pelo_robo_e_vira_enviada():
    repo, canais = RepoMemoria(), CanaisFalso()
    i = aprovada(repo)
    r = rodar(repo, canais, CerebroFalso())
    m = repo.obter_mensagem(i)
    assert canais.enviadas == [("shopee", "R", "Temos sim.")] and m["status"] == "enviada" and m["resolvido_em"] and r.aprovadas_enviadas == 1
    rodar(repo, canais, CerebroFalso())
    assert len(canais.enviadas) == 1  # nao reenvia


def test_aprovada_com_falha_vira_erro_com_a_mensagem_do_erro():
    repo = RepoMemoria()
    i = aprovada(repo)
    rodar(repo, CanaisFalso(falha_envio="token expirado"), CerebroFalso())
    m = repo.obter_mensagem(i)
    assert m["status"] == "erro" and "token expirado" in m["erro"] and m["resposta_final"] == "Temos sim."


def test_aprovada_de_canal_desligado_fica_esperando_sem_virar_erro():
    repo, canais = RepoMemoria(), CanaisFalso()
    i = aprovada(repo, canal="shopee")
    rodar(repo, canais, CerebroFalso(), cfg(SHOPEE_ATIVO="0"))
    assert repo.obter_mensagem(i)["status"] == "aprovada" and canais.enviadas == []


def test_aprovacao_e_correcao_viram_exemplos_do_proximo_prompt():
    repo = RepoMemoria()
    aprovada(repo, editada=False, texto="e couro?", final="É sintético de ótima qualidade.", categoria="pre_venda_material")
    aprovada(repo, editada=True, texto="mede quanto?", final="A altura é de 8 cm.", categoria="pre_venda_medida")
    rodar(repo, CanaisFalso(), CerebroFalso())
    por_origem = {e["origem"]: e for e in repo.exemplos}
    assert por_origem["aprovado"]["resposta"] == "É sintético de ótima qualidade."
    assert por_origem["editado"]["categoria"] == "pre_venda_medida" and por_origem["editado"]["canal"] == "shopee"

    class Cli:  # o proximo prompt do Claude ja traz os dois
        def __init__(self): self.sistema = None
        messages = None
    capturado = {}
    import json
    from types import SimpleNamespace
    def criar(**kw):
        capturado.update(kw)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(
            {"categoria": "outro", "resposta": "", "confianca": 0, "nota_interna": ""}))])
    cli = SimpleNamespace(messages=SimpleNamespace(create=criar))
    Cerebro(cfg(), repo, cliente=cli, regras="r").analisar("shopee", {}, "oi")
    texto = capturado["system"][1]["text"]
    assert "É sintético de ótima qualidade." in texto and "A altura é de 8 cm." in texto


def test_outro_nao_vira_exemplo_nem_envio_auto_nao_conta():
    repo = RepoMemoria()
    registrar_exemplo(repo, {"canal": "shopee", "categoria": "outro", "texto_cliente": "x", "resposta_final": "y", "editada": False})
    assert repo.exemplos == []
    modo_auto(repo)
    rodar(repo, CanaisFalso([entrada()]), CerebroFalso())
    assert repo.exemplos == [] and repo.contagens_treino() == {}  # envio automatico nao treina nem conta como revisao


# ================================================================= promocao

def enviadas_pelo_painel(repo, sem_edicao, com_edicao, categoria="pre_venda_numeracao", sugerida=None):
    for i in range(sem_edicao + com_edicao):
        n = repo.inserir_mensagem({"canal": "shopee", "conta": "s", "ref_externa": "r", "ultima_msg_id": f"p{len(repo.mensagens)}",
                                   "texto_cliente": "x", "categoria": categoria,
                                   "categoria_sugerida": sugerida or categoria})
        repo.atualizar_mensagem(n, status="enviada", editada=i >= sem_edicao)


def test_20_revisoes_com_90_por_cento_sem_edicao_promove_para_auto():
    repo = RepoMemoria()
    enviadas_pelo_painel(repo, 18, 2)
    assert avaliar_promocoes(repo, cfg()) == ["pre_venda_numeracao"]
    assert repo.obter_modos()["pre_venda_numeracao"] == "auto"


@pytest.mark.parametrize("sem,com", [(19, 0), (17, 2), (17, 3), (10, 0)])
def test_abaixo_de_20_revisoes_ou_de_90_por_cento_nao_promove(sem, com):
    repo = RepoMemoria()
    enviadas_pelo_painel(repo, sem, com)
    assert avaliar_promocoes(repo, cfg()) == []
    assert repo.obter_modos()["pre_venda_numeracao"] == "revisar"


def test_categoria_corrigida_pelo_humano_nao_conta_como_aprovada():
    repo = RepoMemoria()
    # o Claude sugeriu numeracao, a pessoa trocou a categoria: 20 revisoes, todas editadas
    enviadas_pelo_painel(repo, 0, 20, categoria="pre_venda_outros", sugerida="pre_venda_numeracao")
    assert avaliar_promocoes(repo, cfg()) == []
    assert {c: m for c, m in repo.obter_modos().items() if c != "sem_conteudo"} == {c: "revisar" for c in CATEGORIAS_MENOS_SEM_CONTEUDO}


def test_outro_nunca_e_promovida_mesmo_com_historico_perfeito():
    repo = RepoMemoria()
    enviadas_pelo_painel(repo, 50, 0, categoria="outro")
    assert avaliar_promocoes(repo, cfg()) == [] and repo.obter_modos()["outro"] == "revisar"


def test_promocao_automatica_pode_ser_desligada_e_limiares_sao_configuraveis():
    repo = RepoMemoria()
    enviadas_pelo_painel(repo, 5, 0)
    assert avaliar_promocoes(repo, cfg(PROMOCAO_AUTOMATICA="0", MIN_REVISOES="5")) == []
    assert avaliar_promocoes(repo, cfg(MIN_REVISOES="5")) == ["pre_venda_numeracao"]


def test_depois_de_promovida_a_proxima_mensagem_segue_o_modo_auto_no_mesmo_ciclo():
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    enviadas_pelo_painel(repo, 20, 0)
    r = rodar(repo, canais, CerebroFalso())
    assert r.promovidas == ["pre_venda_numeracao"] and r.enviadas_auto == 1


def test_promovida_nao_e_promovida_de_novo_e_o_ciclo_volta_ao_normal():
    repo = RepoMemoria()
    enviadas_pelo_painel(repo, 20, 0)
    assert avaliar_promocoes(repo, cfg()) and avaliar_promocoes(repo, cfg()) == []


# ================================================================= aviso a equipe

class NotificadorFalso:
    def __init__(self, falha=False):
        self.falha, self.avisos = falha, []

    def avisar(self, pendentes):
        if self.falha:
            raise RuntimeError("whatsapp fora do ar")
        self.avisos.append(len(pendentes))


def test_equipe_e_avisada_uma_vez_por_mensagem_pendente():
    repo, canais, nt = RepoMemoria(), CanaisFalso([entrada(1), entrada(2)]), NotificadorFalso()
    r1 = rodar(repo, canais, CerebroFalso(), notificador=nt)
    r2 = rodar(repo, canais, CerebroFalso(), notificador=nt)
    assert nt.avisos == [2] and r1.avisadas == 2 and r2.avisadas == 0
    assert all(m["notificada_em"] for m in repo.listar_mensagens())


def test_so_novas_pendentes_geram_novo_aviso():
    repo, nt = RepoMemoria(), NotificadorFalso()
    rodar(repo, CanaisFalso([entrada(1)]), CerebroFalso(), notificador=nt)
    rodar(repo, CanaisFalso([entrada(1), entrada(2)]), CerebroFalso(), notificador=nt)
    assert nt.avisos == [1, 1]


def test_aviso_que_falha_nao_derruba_o_ciclo_e_e_tentado_de_novo():
    repo, canais = RepoMemoria(), CanaisFalso([entrada()])
    r = rodar(repo, canais, CerebroFalso(), notificador=NotificadorFalso(falha=True))
    assert r.novas == 1 and r.avisadas == 0 and repo.listar_mensagens()[0]["notificada_em"] is None
    nt = NotificadorFalso()
    rodar(repo, canais, CerebroFalso(), notificador=nt)
    assert nt.avisos == [1]


def test_enviada_automaticamente_nao_gera_aviso():
    repo, nt = RepoMemoria(), NotificadorFalso()
    modo_auto(repo)
    rodar(repo, CanaisFalso([entrada()]), CerebroFalso(), notificador=nt)
    assert nt.avisos == []


def test_erro_de_envio_tambem_avisa_a_equipe():
    repo, nt = RepoMemoria(), NotificadorFalso()
    modo_auto(repo)
    rodar(repo, CanaisFalso([entrada()], falha_envio="x"), CerebroFalso(), notificador=nt)
    assert nt.avisos == [1]


# ================================================================= programa (agente.py)

def test_agente_uma_vez_roda_um_ciclo_e_sai(monkeypatch):
    from atendimento import agente
    repo, canais, cer = RepoMemoria(), CanaisFalso([entrada()]), CerebroFalso()
    monkeypatch.setattr(agente, "load_dotenv", lambda: None)
    monkeypatch.setattr(agente, "montar", lambda config, notificador=None: (repo, canais, cer, None))
    agente.main(["--uma-vez"])
    assert len(repo.listar_mensagens()) == 1


def test_agente_sobrevive_a_um_ciclo_que_explode(monkeypatch):
    from atendimento import agente
    class Quebrado(CanaisFalso):
        def coletar(self):
            raise RuntimeError("supabase fora do ar")
    monkeypatch.setattr(agente, "load_dotenv", lambda: None)
    monkeypatch.setattr(agente, "montar", lambda config, notificador=None: (RepoMemoria(), Quebrado(), CerebroFalso(), None))
    agente.main(["--uma-vez"])  # nao levanta: o erro e registrado e o programa segue/encerra normalmente


# ================================================================= prazo de resposta e limpeza da fila

def _recebida(horas_atras):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(hours=horas_atras)).isoformat()


def _com_data(n, horas_atras, canal="shopee", conta="shopee_1"):
    e = entrada(n, canal, conta)
    return Entrada(e.canal, e.conta, e.ref_externa, e.ultima_msg_id, e.destinatario, e.texto_cliente,
                   {**e.contexto, "recebida_em": _recebida(horas_atras)})


def test_mensagem_ja_vencida_nao_entra_na_fila_nem_gasta_chamada_ao_claude():
    repo, cerebro = RepoMemoria(), CerebroFalso()
    r = rodar(repo, CanaisFalso([_com_data(1, 30), _com_data(2, 2)]), cerebro)
    assert r.novas == 1 and len(cerebro.chamadas) == 1 and len(repo.mensagens) == 1


def test_pendente_que_vence_sai_da_fila_e_ganha_motivo():
    repo = RepoMemoria()
    rodar(repo, CanaisFalso([_com_data(1, 23)]), CerebroFalso())
    (m,) = repo.mensagens.values()
    assert m["status"] == "pendente"
    # o relogio anda: a mesma mensagem agora esta com 25 h
    repo.atualizar_mensagem(m["id"], contexto={**m["contexto"], "recebida_em": _recebida(25)})
    r = rodar(repo, CanaisFalso([_com_data(1, 25)]), CerebroFalso())
    m = repo.obter_mensagem(m["id"])
    assert r.removidas == 1 and m["status"] == "descartada" and m["contexto"]["agente"]["descartado_por"] == "(prazo_vencido)"


def test_sem_data_nunca_vence_e_aprovada_nao_e_mexida():
    repo = RepoMemoria()
    rodar(repo, CanaisFalso([entrada(1)]), CerebroFalso())
    (m,) = repo.mensagens.values()
    r = rodar(repo, CanaisFalso([entrada(1)]), CerebroFalso())
    assert r.removidas == 0 and repo.obter_mensagem(m["id"])["status"] == "pendente"
    repo.atualizar_mensagem(m["id"], status="aprovada", contexto={"recebida_em": _recebida(99)})
    assert rodar(repo, CanaisFalso([entrada(1)]), CerebroFalso()).removidas == 0


def test_pergunta_publica_respondida_no_proprio_ml_sai_da_fila_mas_so_se_a_coleta_da_conta_funcionou():
    repo = RepoMemoria()
    rodar(repo, CanaisFalso([entrada(1, "ml_pergunta", "meli_conta_1"), entrada(2, "ml_pergunta", "meli_conta_2")]), CerebroFalso())
    # a pergunta 1 foi respondida no app do ML; a conta 2 falhou na coleta (nao da pra afirmar nada dela)
    r = rodar(repo, CanaisFalso([], erros=["ML meli_conta_2: ConnectionError: x"]), CerebroFalso())
    status = {m["ref_externa"]: m["status"] for m in repo.mensagens.values()}
    assert r.removidas == 1 and status == {"R1": "descartada", "R2": "pendente"}
    # chats (shopee/ml_mensagem) nao sao descartados por sumirem: ler a conversa no app tambem a tira da lista de nao lidas
    repo2 = RepoMemoria()
    rodar(repo2, CanaisFalso([entrada(1)]), CerebroFalso())
    assert rodar(repo2, CanaisFalso([]), CerebroFalso()).removidas == 0


# ================================================================= mensagem sem pergunta (botao de chat, saudacao)

BOTAO = "Conversar com Vendedor\n" * 3


def test_sem_pergunta_so_reconhece_frases_conhecidas():
    from atendimento.sem_conteudo import sem_pergunta

    for texto in (BOTAO, "Conversar com Vendedor", "Oi!", "  olá, bom dia 😊 ", "Boa tarde. Conversar com o vendedor"):
        assert sem_pergunta(texto), texto
    for texto in ("", "👍", "Tem 36?", "Oi, tem 36?", "Conversar com vendedor sobre o pedido 123", "Obrigada!", "Quero trocar"):
        assert not sem_pergunta(texto), texto


def test_botao_de_chat_da_shopee_e_respondido_sozinho_sem_chamar_o_claude_e_sem_configurar_nada():
    repo, cerebro = RepoMemoria(), CerebroFalso()
    canais = CanaisFalso([entrada(1, texto=BOTAO)])
    resumo = rodar(repo, canais, cerebro)
    assert cerebro.chamadas == [] and resumo.enviadas_auto == 1 and resumo.para_revisar == 0
    canal, ref, texto = canais.enviadas[0]
    assert (canal, ref) == ("shopee", "R1") and "dúvida" in texto
    m = repo.listar_mensagens(["enviada_auto"])[0]
    assert m["categoria"] == "sem_conteudo" and m["resposta_final"] == texto


def test_ml_mensagem_tambem_e_a_pergunta_publica_do_ml_nunca():
    repo = RepoMemoria()
    canais = CanaisFalso([entrada(1, canal="ml_mensagem", conta="ml_1", texto="Oi"),
                          entrada(2, canal="ml_pergunta", conta="ml_1", texto="Oi")])
    rodar(repo, canais, CerebroFalso(ok(conf=0.5)))
    assert [c for c, *_ in canais.enviadas] == ["ml_mensagem"]


def test_oi_no_meio_de_uma_conversa_com_assunto_vai_para_o_claude_e_a_pessoa():
    repo, cerebro = RepoMemoria(), CerebroFalso(ok("outro", conf=0.4))
    e = entrada(1, texto="Oi")
    e.contexto["historico"] = [{"de": "cliente", "texto": "O solado descolou"}, {"de": "loja", "texto": "Mande fotos"}]
    resumo = rodar(repo, CanaisFalso([e]), cerebro)
    assert len(cerebro.chamadas) == 1 and resumo.enviadas_auto == 0 and resumo.para_revisar == 1


def test_nao_repete_a_resposta_padrao_se_a_loja_acabou_de_mandar_o_mesmo_texto():
    from atendimento.sem_conteudo import RESPOSTA

    repo, cerebro = RepoMemoria(), CerebroFalso(ok("outro", conf=0.4))
    e = entrada(1, texto=BOTAO)
    e.contexto["historico"] = [{"de": "cliente", "texto": BOTAO}, {"de": "loja", "texto": RESPOSTA}]
    resumo = rodar(repo, CanaisFalso([e]), cerebro)
    assert len(cerebro.chamadas) == 1 and resumo.enviadas_auto == 0


def test_equipe_pode_voltar_a_categoria_para_revisar_e_o_robo_obedece():
    repo, cerebro = RepoMemoria(), CerebroFalso()
    assert repo.obter_modos()["sem_conteudo"] == "auto"
    repo.definir_modo("sem_conteudo", "revisar")
    resumo = rodar(repo, CanaisFalso([entrada(1, texto=BOTAO)]), cerebro)
    assert resumo.enviadas_auto == 0 and resumo.para_revisar == 1 and cerebro.chamadas == []


def test_resposta_padrao_passa_nas_checagens_de_codigo_e_cabe_nos_limites():
    from atendimento import checagens
    from atendimento.modelos import CATEGORIAS_DO_MODELO, LIMITE_CARACTERES
    from atendimento.sem_conteudo import CANAIS_COM_RESPOSTA_PADRAO, RESPOSTA

    for canal in CANAIS_COM_RESPOSTA_PADRAO:
        assert checagens.checar(RESPOSTA, canal) == [] and len(RESPOSTA) <= LIMITE_CARACTERES[canal]
    assert "sem_conteudo" not in CATEGORIAS_DO_MODELO


# ================================================================= conversa com varias mensagens

def _aberta(repo, ref, ult, status="pendente", canal="shopee", conta="s"):
    i = repo.inserir_mensagem({"canal": canal, "conta": conta, "ref_externa": ref, "ultima_msg_id": ult, "destinatario": "d",
                               "texto_cliente": f"msg {ult}", "status": status})
    return i


def test_limpeza_deixa_so_a_mensagem_mais_nova_de_cada_conversa():
    from atendimento.canais.base import Coleta
    from atendimento.ciclo import limpar_fila

    repo = RepoMemoria()
    ids = [_aberta(repo, "conv1", f"m{n}") for n in range(3)]
    outra = _aberta(repo, "conv2", "x1")
    perg_a, perg_b = (_aberta(repo, q, q, canal="ml_pergunta", conta="c") for q in ("q1", "q2"))
    n = limpar_fila(repo, cfg(), Coleta(entradas=[types.SimpleNamespace(canal="ml_pergunta", conta="c", ref_externa=q) for q in ("q1", "q2")], erros=[]))
    assert n == 2
    estado = {i: repo.obter_mensagem(i)["status"] for i in ids + [outra, perg_a, perg_b]}
    assert estado == {ids[0]: "descartada", ids[1]: "descartada", ids[2]: "pendente", outra: "pendente", perg_a: "pendente", perg_b: "pendente"}
    assert repo.obter_mensagem(ids[0])["contexto"]["agente"]["descartado_por"] == "(substituida_por_mensagem_mais_nova)"


def test_limpeza_tambem_tira_a_antiga_quando_a_mais_nova_ja_foi_respondida_e_nao_mexe_na_aprovada():
    from atendimento.canais.base import Coleta
    from atendimento.ciclo import limpar_fila

    repo = RepoMemoria()
    velha = _aberta(repo, "conv1", "m1")
    nova = _aberta(repo, "conv1", "m2", status="enviada")
    aprovada = _aberta(repo, "conv2", "a1", status="aprovada")
    _aberta(repo, "conv2", "a2")
    limpar_fila(repo, cfg(), Coleta(entradas=[], erros=[]))
    assert repo.obter_mensagem(velha)["status"] == "descartada" and repo.obter_mensagem(nova)["status"] == "enviada"
    assert repo.obter_mensagem(aprovada)["status"] == "aprovada"  # ja aprovada: o envio segue


def test_fila_mostra_uma_entrada_por_conversa():
    repo = RepoMemoria()
    for n in range(3):
        _aberta(repo, "conv1", f"m{n}")
    _aberta(repo, "conv2", "x")
    assert sorted(m["ultima_msg_id"] for m in listar_fila(repo)) == ["m2", "x"]


def test_mensagem_aberta_antiga_recebe_foto_produto_e_rastreio_sem_trocar_o_que_ja_tem():
    from atendimento.ciclo import completar_contexto_das_abertas

    repo = RepoMemoria()
    i = repo.inserir_mensagem({"canal": "shopee", "conta": "s", "ref_externa": "c1", "ultima_msg_id": "m1", "destinatario": "d",
                               "texto_cliente": "x", "contexto": {"produto": "Nome antigo", "historico": []}})
    e = Entrada("shopee", "s", "c1", "m1", "d", "x", {"foto": "https://f/1.jpg", "produto": "Nome novo", "entrega": {"previsao": "20/12/2026"}})
    outra = Entrada("shopee", "s", "c9", "m9", "d", "y", {"foto": "https://f/2.jpg"})
    assert completar_contexto_das_abertas(repo, [e, outra]) == 1
    ctx = repo.obter_mensagem(i)["contexto"]
    assert ctx["foto"] == "https://f/1.jpg" and ctx["produto"] == "Nome antigo" and ctx["entrega"] == {"previsao": "20/12/2026"} and ctx["historico"] == []
    assert completar_contexto_das_abertas(repo, [e]) == 0  # nada novo a acrescentar
