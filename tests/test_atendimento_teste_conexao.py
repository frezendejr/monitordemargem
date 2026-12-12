import pytest

from atendimento import teste_conexao as tc
from atendimento.config import Config

ISCA_TEXTO = "ISCA-TEXTO-DO-CLIENTE"
ISCA_NOME = "ISCA-NOME-PRIVADO"
CFG = Config.do_ambiente({"ML_CONTAS": "ml_a", "SHOPEE_LOJAS": "sp_a"})


# ------------------------------------------------------------------ clientes falsos

class MLFalso:
    """Tem metodos de escrita que explodem se alguem chamar."""

    def __init__(self, perguntas=None, nao_lidas=None, mensagens=None, marca_ao_ler=False, erro=None):
        self.perguntas = perguntas if perguntas is not None else []
        self.nao_lidas = list(nao_lidas or [])
        self.mensagens = mensagens or {}
        self.marca_ao_ler = marca_ao_ler
        self.erro = erro
        self.leituras = []

    def obter_seller_id(self):
        if self.erro:
            raise self.erro
        return 1000

    def listar_perguntas_sem_resposta(self, limite=50):
        return self.perguntas

    def obter_item(self, item_id):
        return {"title": "Produto " + ISCA_NOME}

    def listar_mensagens_nao_lidas(self):
        return list(self.nao_lidas)

    def obter_mensagens(self, resource, marcar_lida=False):
        self.leituras.append((resource, marcar_lida))
        if self.marca_ao_ler or marcar_lida:
            self.nao_lidas = [n for n in self.nao_lidas if n["resource"] != resource]
        return {"messages": self.mensagens[resource]}

    def responder_pergunta(self, *a, **k):
        raise AssertionError("ESCREVEU: responder_pergunta")

    def enviar_mensagem(self, *a, **k):
        raise AssertionError("ESCREVEU: enviar_mensagem")

    def _requisitar(self, *a, **k):
        raise AssertionError("ESCREVEU: _requisitar")


PERGUNTA = {"id": 111222333, "text": ISCA_TEXTO, "item_id": "MLB999", "from": {"id": 555}, "status": "UNANSWERED"}
MSG_ML = [
    {"id": "m1", "from": {"user_id": 1000}, "text": "oi " + ISCA_TEXTO, "message_date": {"created": "2026-12-01T10:00:00"}},
    {"id": "m2", "from": {"user_id": 555, "name": ISCA_NOME}, "text": ISCA_TEXTO, "message_date": {"created": "2026-12-01T11:00:00"},
     "message_attachments": []},
]
RES = "/packs/123456789/sellers/1000"


class ShopeeFalso:
    def __init__(self, nao_lidas=None, todas=None, mensagens=None, erro=None):
        self.nao_lidas, self.todas = nao_lidas or [], todas or []
        self.mensagens = mensagens or []
        self.erro = erro
        self.chamadas = []

    def listar_conversas_nao_lidas(self, page_size=25, tipo="unread"):
        self.chamadas.append(("lista", tipo))
        if self.erro:
            raise self.erro
        return self.nao_lidas if tipo == "unread" else self.todas

    def obter_mensagens_conversa(self, conversation_id, page_size=20):
        self.chamadas.append(("msgs", conversation_id))
        return self.mensagens

    def enviar_mensagem(self, *a, **k):
        raise AssertionError("ESCREVEU: enviar_mensagem")

    def marcar_conversa_lida(self, *a, **k):
        raise AssertionError("ESCREVEU: marcar_conversa_lida")

    def _post(self, *a, **k):
        raise AssertionError("ESCREVEU: _post")


CONVERSA = {"conversation_id": "9001", "to_id": 777, "to_name": ISCA_NOME, "unread_count": 2, "latest_message_content": {"text": ISCA_TEXTO}}
MSG_SP = [
    {"message_id": "a1", "from_id": 777, "message_type": "text", "content": {"text": ISCA_TEXTO}, "created_timestamp": 10},
    {"message_id": "a2", "from_id": 777, "message_type": "image", "content": {"image_url": "https://x/" + ISCA_TEXTO}, "created_timestamp": 11},
]


def estados(passos):
    return {p.nome: p.estado for p in passos}


# ------------------------------------------------------------------ somente leitura

@pytest.mark.parametrize("metodo", ["enviar_mensagem", "responder_pergunta", "marcar_conversa_lida", "_requisitar", "_post", "obter_pedido"])
def test_filtro_bloqueia_qualquer_escrita(metodo):
    c = tc.SomenteLeitura(MLFalso())
    with pytest.raises(PermissionError):
        getattr(c, metodo)


def test_filtro_nao_deixa_trocar_nada_nem_marcar_lida():
    ml = MLFalso(nao_lidas=[{"resource": RES, "count": 1}], mensagens={RES: MSG_ML})
    c = tc.SomenteLeitura(ml)
    with pytest.raises(PermissionError):
        c.qualquer = 1
    c.obter_mensagens(RES, marcar_lida=True)  # tentativa de marcar
    assert ml.leituras == [(RES, False)]


# ------------------------------------------------------------------ estrutura sem conteudo

def test_achatar_mostra_tipos_e_so_libera_valor_de_enumeracao():
    campos = tc.resumir_campos([{"text": ISCA_TEXTO, "from": {"id": 5, "nome": ISCA_NOME}, "message_type": "image", "anexos": []}])
    assert campos["text"]["tipos"] == {"texto"} and campos["from.id"]["tipos"] == {"numero"}
    assert campos["anexos"]["tipos"] == {"lista vazia"}
    assert campos["message_type"]["valores"] == {"image"}
    todo = " ".join(tc.descrever_campos(campos, 1))
    assert ISCA_TEXTO not in todo and ISCA_NOME not in todo


def test_campo_presente_so_em_alguns_itens_e_sinalizado():
    campos = tc.resumir_campos([{"a": 1, "b": 2}, {"a": 1}])
    assert "(so em 1 de 2)" in " ".join(tc.descrever_campos(campos, 2))


def test_mascarar_tira_ids_longos():
    assert "123456789" not in tc.mascarar("falhou /packs/123456789/x") and len(tc.mascarar("x" * 1000)) == 300


# ------------------------------------------------------------------ Mercado Livre

def test_ml_tudo_certo_e_confirma_que_ler_nao_marca_como_lida():
    ml = MLFalso(perguntas=[PERGUNTA], nao_lidas=[{"resource": RES, "count": 1}], mensagens={RES: MSG_ML})
    passos = tc.testar_ml("ml_a", ml, 1, "")
    assert estados(passos) == {"login e token": "ok", "perguntas publicas": "ok", "mensagens pos-venda": "ok"}
    texto = "\n".join(passos[2].linhas)
    assert "ler nao marcou como lida (confirmado)" in texto and "/packs/N/sellers/N" in texto
    assert "o robo montaria 1 de 1 pergunta" in "\n".join(passos[1].linhas)


def test_ml_detecta_que_ler_marcou_como_lida_e_para():
    outro = "/packs/987654321/sellers/1000"
    ml = MLFalso(nao_lidas=[{"resource": RES, "count": 1}, {"resource": outro, "count": 1}],
                 mensagens={RES: MSG_ML, outro: MSG_ML}, marca_ao_ler=True)
    p = tc.testar_ml("ml_a", ml, 5, "")[2]
    assert p.estado == "falhou" and "MARCOU como lida" in "\n".join(p.linhas)
    assert len(ml.leituras) == 1  # parou na primeira, para nao marcar mais nenhuma


def test_ml_sem_nada_para_olhar_fica_em_atencao_nao_ok():
    passos = tc.testar_ml("ml_a", MLFalso(), 1, "")
    assert estados(passos)["perguntas publicas"] == "atencao" and estados(passos)["mensagens pos-venda"] == "atencao"


def test_ml_campo_esperado_ausente_e_apontado():
    sem_data = [{"id": "m2", "from": {"user_id": 555}, "text": "x"}]
    ml = MLFalso(nao_lidas=[{"resource": RES, "count": 1}], mensagens={RES: sem_data})
    p = tc.testar_ml("ml_a", ml, 1, "")[2]
    assert p.estado == "atencao" and "message_date.created ou message_date.received" in "\n".join(p.linhas)


def test_ml_conversa_mediada_sem_agente_avisa():
    res = "/conversations/ABC123456"
    ml = MLFalso(nao_lidas=[{"resource": res, "count": 1}], mensagens={res: MSG_ML})
    p = tc.testar_ml("ml_a", ml, 1, "")[2]
    assert p.estado == "atencao" and "ML_AGENT_USER_ID" in "\n".join(p.linhas)


def test_ml_token_ruim_para_no_login_com_dica():
    passos = tc.testar_ml("ml_a", MLFalso(erro=RuntimeError("GET /users/me falhou: 401 invalid_token")), 1, "")
    assert len(passos) == 1 and passos[0].estado == "falhou" and "token recusado" in "\n".join(passos[0].linhas)


def test_ml_403_vira_dica_de_permissao():
    class Sem403(MLFalso):
        def listar_mensagens_nao_lidas(self):
            raise RuntimeError("GET /messages/unread falhou: 403 forbidden")
    p = tc.testar_ml("ml_a", Sem403(), 1, "")[2]
    assert p.estado == "falhou" and "sem permissao" in "\n".join(p.linhas)


# ------------------------------------------------------------------ Shopee

def test_shopee_tudo_certo():
    sp = ShopeeFalso(nao_lidas=[CONVERSA], mensagens=MSG_SP)
    passos = tc.testar_shopee("sp_a", sp, 1)
    assert estados(passos) == {"conversas do chat": "ok", "mensagens da conversa": "ok"}
    assert "o robo montaria uma entrada desta conversa: sim" in "\n".join(passos[1].linhas)
    assert ("lista", "all") not in sp.chamadas


def test_shopee_sem_nao_lidas_olha_conversas_lidas_e_marca_atencao():
    sp = ShopeeFalso(nao_lidas=[], todas=[CONVERSA], mensagens=MSG_SP)
    passos = tc.testar_shopee("sp_a", sp, 1)
    assert ("lista", "all") in sp.chamadas and ("msgs", "9001") in sp.chamadas
    assert passos[0].estado == "atencao" and passos[1].estado == "ok"


def test_shopee_sem_permissao_do_chat():
    passos = tc.testar_shopee("sp_a", ShopeeFalso(erro=RuntimeError("Erro da API Shopee: error_permission")), 1)
    assert passos[0].estado == "falhou" and "sem permissao" in "\n".join(passos[0].linhas) and len(passos) == 1


def test_shopee_campo_esperado_ausente():
    msgs = [{"message_id": "a1", "from_id": 777, "message_type": "text", "content": {"text": "x"}}]  # sem created_timestamp
    passos = tc.testar_shopee("sp_a", ShopeeFalso(nao_lidas=[CONVERSA], mensagens=msgs), 1)
    assert passos[1].estado == "atencao" and "created_timestamp" in "\n".join(passos[1].linhas)


# ------------------------------------------------------------------ execucao completa

def rodar(ml, sp, **kw):
    return tc.executar(CFG, fabrica_ml=lambda c: ml, fabrica_shopee=lambda l, a: sp, env={}, **kw)


def test_relatorio_completo_nao_vaza_nenhum_dado_de_cliente():
    ml = MLFalso(perguntas=[PERGUNTA], nao_lidas=[{"resource": RES, "count": 1}], mensagens={RES: MSG_ML})
    sp = ShopeeFalso(nao_lidas=[CONVERSA], mensagens=MSG_SP)
    saida = tc.formatar(rodar(ml, sp))
    for segredo in (ISCA_TEXTO, ISCA_NOME, "123456789", "111222333", "777", "555"):
        assert segredo not in saida
    assert "Mercado Livre - ml_a" in saida and "Shopee - sp_a" in saida and "Resumo:" in saida


def test_conta_sem_credencial_nao_derruba_as_outras():
    def sem_env(conta):
        raise KeyError("ML_APP_ID_ML_A")
    secoes = tc.executar(CFG, fabrica_ml=sem_env, fabrica_shopee=lambda l, a: ShopeeFalso(nao_lidas=[CONVERSA], mensagens=MSG_SP), env={})
    por_titulo = {t: ps for t, ps in secoes}
    assert por_titulo["Mercado Livre - ml_a"][0].estado == "falhou"
    assert "faltam variaveis" in "\n".join(por_titulo["Mercado Livre - ml_a"][0].linhas)
    assert por_titulo["Shopee - sp_a"][0].estado == "ok"
    assert tc.codigo_saida(secoes) == 1


def test_filtros_de_canal_e_conta():
    ml, sp = MLFalso(), ShopeeFalso()
    assert [t for t, _ in rodar(ml, sp, canal="ml")] == ["Ambiente", "Mercado Livre - ml_a"]
    assert [t for t, _ in rodar(ml, sp, canal="shopee")] == ["Ambiente", "Shopee - sp_a"]
    assert [t for t, _ in rodar(ml, sp, conta="outra")] == ["Ambiente"]


def test_ambiente_mostra_so_presenca():
    p = tc.verificar_ambiente(CFG, {"ANTHROPIC_API_KEY": "sk-ant-SEGREDO", "SUPABASE_URL": "https://x"})[0]
    texto = "\n".join(p.linhas)
    assert "sk-ant-SEGREDO" not in texto and "https://x" not in texto
    assert "ANTHROPIC_API_KEY: definida" in texto and "SUPABASE_SERVICE_ROLE_KEY: AUSENTE" in texto


def test_codigo_de_saida_so_falha_quando_ha_falha():
    ok = rodar(MLFalso(perguntas=[PERGUNTA], nao_lidas=[{"resource": RES, "count": 1}], mensagens={RES: MSG_ML}),
               ShopeeFalso(nao_lidas=[CONVERSA], mensagens=MSG_SP))
    assert tc.codigo_saida(ok) == 0
    assert tc.codigo_saida(rodar(MLFalso(erro=RuntimeError("401")), ShopeeFalso())) == 1
