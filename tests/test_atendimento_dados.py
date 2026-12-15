import pytest

from atendimento.config import Config
from atendimento.modelos import CATEGORIAS, LIMITE_CARACTERES, familia_canal
from atendimento.repositorio import RepoMemoria, RepoSupabase
from atendimento.seeds import SEEDS, carregar_seeds


def _msg(**kw):
    base = {
        "canal": "ml_pergunta", "conta": "meli_conta_2", "ref_externa": "Q1", "ultima_msg_id": "m1",
        "texto_cliente": "tem 36?", "contexto": {}, "categoria": "pre_venda_numeracao",
        "categoria_sugerida": "pre_venda_numeracao", "confianca": 0.9, "rascunho": "sim",
    }
    base.update(kw)
    return base


def test_mensagem_repetida_nao_duplica():
    r = RepoMemoria()
    assert r.inserir_mensagem(_msg()) == 1
    assert r.inserir_mensagem(_msg()) is None  # mesma (canal, conta, ultima_msg_id)
    assert len(r.listar_mensagens()) == 1


def test_mesma_mensagem_em_contas_diferentes_nao_colide():
    r = RepoMemoria()
    assert r.inserir_mensagem(_msg(conta="meli_conta_1")) is not None
    assert r.inserir_mensagem(_msg(conta="meli_conta_2")) is not None


def test_status_invalido_e_recusado():
    r = RepoMemoria()
    with pytest.raises(ValueError):
        r.inserir_mensagem(_msg(status="qualquer"))
    mid = r.inserir_mensagem(_msg())
    with pytest.raises(ValueError):
        r.atualizar_mensagem(mid, status="x")


def test_seeds_sao_idempotentes_e_cobrem_categorias():
    r = RepoMemoria()
    assert carregar_seeds(r) == len(SEEDS) == 14
    assert carregar_seeds(r) == 0
    assert r.contar_exemplos("seed") == 14
    cats = {e["categoria"] for e in r.exemplos}
    assert cats <= set(CATEGORIAS) and "outro" not in cats


def test_exemplos_filtram_por_canal_e_priorizam_editado():
    r = RepoMemoria()
    carregar_seeds(r)
    # defeito_produto: um seed da shopee e um do ml
    shopee = r.listar_exemplos("defeito_produto", "shopee")
    ml = r.listar_exemplos("defeito_produto", "ml_mensagem")
    assert [e["canal"] for e in shopee] == ["shopee"]
    assert [e["canal"] for e in ml] == ["ml"]
    # exemplo editado vem antes do aprovado e do seed
    r.inserir_exemplo("defeito_produto", "shopee", "p1", "r1", "aprovado")
    r.inserir_exemplo("defeito_produto", "shopee", "p2", "r2", "editado")
    ordem = [e["origem"] for e in r.listar_exemplos("defeito_produto", "shopee")]
    assert ordem == ["editado", "aprovado", "seed"]


def test_exemplos_limitados_a_4_por_categoria():
    r = RepoMemoria()
    for i in range(10):
        r.inserir_exemplo("pre_venda_outros", None, f"p{i}", f"r{i}", "aprovado")
    assert len(r.listar_exemplos("pre_venda_outros", "shopee")) == 4


def test_modos_comecam_em_revisar_e_outro_nunca_vira_auto():
    r = RepoMemoria()
    assert {m for c, m in r.obter_modos().items() if c != "sem_conteudo"} == {"revisar"}  # so sem_conteudo nasce auto
    r.definir_modo("agradecimento", "auto")
    assert r.obter_modos()["agradecimento"] == "auto"
    with pytest.raises(ValueError):
        r.definir_modo("outro", "auto")
    with pytest.raises(ValueError):
        r.definir_modo("categoria_inexistente", "auto")


def test_contagens_treino_sem_edicao_e_categoria_corrigida():
    r = RepoMemoria()
    for i in range(3):  # 3 enviadas sem edicao
        mid = r.inserir_mensagem(_msg(ultima_msg_id=f"a{i}"))
        r.atualizar_mensagem(mid, status="enviada", editada=False)
    mid = r.inserir_mensagem(_msg(ultima_msg_id="b"))  # texto editado
    r.atualizar_mensagem(mid, status="enviada", editada=True)
    mid = r.inserir_mensagem(_msg(ultima_msg_id="c", categoria="outro"))  # humano trocou a categoria
    r.atualizar_mensagem(mid, status="enviada", editada=True)
    mid = r.inserir_mensagem(_msg(ultima_msg_id="d"))  # envio automatico nao conta como revisao
    r.atualizar_mensagem(mid, status="enviada_auto")
    c = r.contagens_treino()["pre_venda_numeracao"]
    assert c == {"revisoes": 5, "sem_edicao": 3}  # contado na categoria que o Claude sugeriu
    assert "outro" not in r.contagens_treino()


def test_familia_canal_e_limites():
    assert familia_canal("shopee") == "shopee"
    assert familia_canal("ml_pergunta") == familia_canal("ml_mensagem") == "ml"
    assert LIMITE_CARACTERES["shopee"] == 600 and LIMITE_CARACTERES["ml_mensagem"] == 350


def test_config_do_ambiente_com_padroes_e_overrides():
    c = Config.do_ambiente({})
    assert (c.modelo, c.intervalo_segundos, c.min_revisoes, c.taxa_aprovacao, c.confianca_minima) == ("claude-sonnet-5-5", 60, 10, 0.9, 0.8)
    assert c.shopee_ativo and c.ml_ativo and c.promocao_automatica
    c = Config.do_ambiente({"SHOPEE_ATIVO": "0", "MIN_REVISOES": "5", "CONFIANCA_MINIMA": "0.7", "MODELO": "x", "PROMOCAO_AUTOMATICA": "0"})
    assert not c.shopee_ativo and c.ml_ativo and not c.promocao_automatica
    assert (c.min_revisoes, c.confianca_minima, c.modelo) == (5, 0.7, "x")
    assert Config.do_ambiente({"MIN_REVISOES": "abc"}).min_revisoes == 10  # invalido -> padrao


class _Resp:
    def __init__(self, dados):
        self._d = dados

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


class _Http:
    def __init__(self, resposta):
        self.chamadas = []
        self.resposta = resposta

    def post(self, url, **kw):
        self.chamadas.append(("post", url, kw))
        return _Resp(self.resposta)

    def get(self, url, **kw):
        self.chamadas.append(("get", url, kw))
        return _Resp(self.resposta)

    def patch(self, url, **kw):
        self.chamadas.append(("patch", url, kw))
        return _Resp(self.resposta)


def test_supabase_insercao_ignora_duplicada_e_usa_service_role():
    http = _Http([])  # lista vazia = conflito ignorado
    repo = RepoSupabase("https://x.supabase.co/", "CHAVE", http)
    assert repo.inserir_mensagem(_msg()) is None
    _, url, kw = http.chamadas[0]
    assert url.endswith("atendimento_mensagens?on_conflict=canal,conta,ultima_msg_id")
    assert "ignore-duplicates" in kw["headers"]["Prefer"]
    assert kw["headers"]["Authorization"] == "Bearer CHAVE"
    http.resposta = [{"id": 7}]
    assert repo.inserir_mensagem(_msg()) == 7


def test_supabase_outro_nao_vira_auto_sem_chamar_a_rede():
    http = _Http([])
    repo = RepoSupabase("https://x.supabase.co", "K", http)
    with pytest.raises(ValueError):
        repo.definir_modo("outro", "auto")
    assert http.chamadas == []


def test_supabase_listar_mensagens_com_varios_status_e_mais_recentes_primeiro():
    http = _Http([])
    repo = RepoSupabase("https://x.supabase.co", "K", http)
    repo.listar_mensagens(["enviada", "descartada"], 50, recentes=True)
    repo.listar_mensagens("pendente")
    repo.listar_mensagens()
    p1, p2, p3 = (c[2]["params"] for c in http.chamadas)
    assert p1["status"] == "in.(enviada,descartada)" and p1["order"] == "id.desc" and p1["limit"] == 50
    assert p2["status"] == "eq.pendente" and p2["order"] == "id.asc"
    assert "status" not in p3


def test_supabase_desativar_usuario_e_erro_se_nao_existe():
    http = _Http([{"usuario": "maria", "ativo": False}])
    repo = RepoSupabase("https://x.supabase.co", "K", http)
    repo.desativar_usuario("maria")
    metodo, url, kw = http.chamadas[0]
    assert metodo == "patch" and url.endswith("/atendimento_usuarios")
    assert kw["params"] == {"usuario": "eq.maria"} and kw["json"] == {"ativo": False}
    http.resposta = []  # nenhuma linha afetada
    with pytest.raises(KeyError):
        repo.desativar_usuario("fantasma")


def test_memoria_desativar_usuario_desconhecido_e_erro():
    with pytest.raises(KeyError):
        RepoMemoria().desativar_usuario("fantasma")


def test_agente_preparar_grava_os_seeds_uma_vez_so():
    from atendimento.agente import preparar
    from atendimento.seeds import SEEDS

    repo = RepoMemoria()
    assert preparar(repo) == len(SEEDS) and repo.contar_exemplos() == len(SEEDS)
    assert preparar(repo) == 0 and repo.contar_exemplos() == len(SEEDS)  # segunda vez nao duplica
