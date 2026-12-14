import threading
import time

import pytest

import ml_client
import shopee_client
import token_lock
from atendimento.canais.base import ErroEnvio
from atendimento.canais.hub import Canais
from atendimento.canais.mercadolivre import ColetorML, montar_entrada_mensagem
from atendimento.canais.shopee import montar_entrada
from atendimento.config import Config
from ml_client import MLApiError, MLClient
from shopee_client import ShopeeApiError, ShopeeClient


class Resp:
    def __init__(self, corpo=None, status=200):
        self._c = corpo if corpo is not None else {}
        self.status_code = status
        self.ok = 200 <= status < 300
        self.text = str(self._c)
        self.content = b"x" if corpo is not None else b""

    def json(self):
        return self._c


# ===================================================================== clientes (HTTP simulado)

def _ml(monkeypatch):
    monkeypatch.setattr(MLClient, "_access_token_valido", lambda self: "tok")
    return MLClient("meli_conta_2", app_id="a", client_secret="s")


def test_ml_responder_pergunta_faz_post_em_answers(monkeypatch):
    cli, chamadas = _ml(monkeypatch), []
    monkeypatch.setattr(ml_client.requests, "request", lambda m, u, **kw: chamadas.append((m, u, kw)) or Resp({"ok": 1}))
    cli.responder_pergunta("123", "Texto")
    m, u, kw = chamadas[0]
    assert (m, u) == ("POST", f"{ml_client.BASE_URL}/answers")
    assert kw["json"] == {"question_id": 123, "text": "Texto"}
    assert kw["headers"]["Authorization"] == "Bearer tok"


def test_ml_enviar_mensagem_posvenda_monta_corpo_e_tag(monkeypatch):
    cli, chamadas = _ml(monkeypatch), []

    def fake(m, u, **kw):
        chamadas.append((m, u, kw))
        return Resp({"id": 1}) if u.endswith("/users/me") is False else Resp({"id": 77})

    monkeypatch.setattr(ml_client.requests, "request", fake)
    cli.enviar_mensagem("/packs/9/sellers/77", 555, "Oi")
    m, u, kw = chamadas[-1]
    assert (m, u) == ("POST", f"{ml_client.BASE_URL}/messages/packs/9/sellers/77")
    assert kw["params"] == {"tag": "post_sale"}
    assert kw["json"] == {"from": {"user_id": "77"}, "to": {"user_id": "555"}, "text": "Oi"}


def test_ml_seller_id_e_buscado_uma_vez(monkeypatch):
    cli, n = _ml(monkeypatch), []
    monkeypatch.setattr(ml_client.requests, "request", lambda m, u, **kw: n.append(u) or Resp({"id": 5}))
    assert cli.obter_seller_id() == cli.obter_seller_id() == 5
    assert len(n) == 1


def test_ml_leitura_nao_marca_como_lida_por_padrao(monkeypatch):
    cli, chamadas = _ml(monkeypatch), []
    monkeypatch.setattr(ml_client.requests, "request", lambda m, u, **kw: chamadas.append(kw) or Resp({"messages": []}))
    cli.obter_mensagens("/packs/1/sellers/2")
    cli.obter_mensagens("/packs/1/sellers/2", marcar_lida=True)
    assert chamadas[0]["params"]["mark_as_read"] == "false" and chamadas[1]["params"]["mark_as_read"] == "true"


def test_ml_erro_http_vira_mlapierror(monkeypatch):
    cli = _ml(monkeypatch)
    monkeypatch.setattr(ml_client.requests, "request", lambda *a, **k: Resp({"message": "x"}, status=400))
    with pytest.raises(MLApiError, match="400"):
        cli.responder_pergunta("1", "t")


def _shopee(monkeypatch):
    monkeypatch.setattr(ShopeeClient, "_tokens_validos", lambda self: {"access_token": "at", "shop_id": "99"})
    return ShopeeClient("shopee_1", ambiente="prod", partner_id="1", partner_key="k")


def test_shopee_enviar_mensagem_assina_e_manda_json(monkeypatch):
    cli, chamadas = _shopee(monkeypatch), []
    monkeypatch.setattr(shopee_client.requests, "post", lambda u, **kw: chamadas.append((u, kw)) or Resp({"error": ""}))
    cli.enviar_mensagem("4242", "Olá")
    u, kw = chamadas[0]
    assert u == f"{shopee_client.BASE_URL_PROD}/api/v2/sellerchat/send_message"
    assert kw["json"] == {"to_id": 4242, "message_type": "text", "content": {"text": "Olá"}}
    assert {"partner_id", "timestamp", "sign", "access_token", "shop_id"} <= set(kw["params"])


def test_shopee_erro_no_corpo_vira_shopeeapierror(monkeypatch):
    cli = _shopee(monkeypatch)
    monkeypatch.setattr(shopee_client.requests, "post", lambda u, **kw: Resp({"error": "error_param", "message": "x"}))
    with pytest.raises(ShopeeApiError):
        cli.enviar_mensagem("1", "t")


def test_shopee_ordena_mensagens_da_mais_antiga_para_a_mais_nova(monkeypatch):
    cli = _shopee(monkeypatch)
    msgs = [{"message_id": "b", "created_timestamp": 20}, {"message_id": "a", "created_timestamp": 10}]
    monkeypatch.setattr(shopee_client.requests, "get", lambda u, **kw: Resp({"response": {"messages": msgs}}))
    assert [m["message_id"] for m in cli.obter_mensagens_conversa("1")] == ["a", "b"]


# ===================================================================== token novo salvo / trava

def _tokens(expirado):
    return {"access_token": "velho" if expirado else "novo", "refresh_token": "r", "expires_in": 21600,
            "obtido_em": time.time() - (30000 if expirado else 10)}


def test_ml_renova_e_salva_o_refresh_token_novo(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(token_lock, "tempfile", type("T", (), {"gettempdir": staticmethod(lambda: str(tmp_path))}))
    ml_client._salvar_tokens("meli_conta_2", {"access_token": "velho", "refresh_token": "r1", "expires_in": 21600})
    dados = ml_client._carregar_tokens("meli_conta_2")
    dados["obtido_em"] = time.time() - 30000
    (tmp_path / "ml_tokens_meli_conta_2.json").write_text(__import__("json").dumps(dados), encoding="utf-8")

    class R:
        ok = True
        def json(self):
            return {"access_token": "novo", "refresh_token": "r2", "expires_in": 21600}

    monkeypatch.setattr(ml_client.requests, "post", lambda *a, **k: R())
    assert MLClient("meli_conta_2", "a", "s")._access_token_valido() == "novo"
    assert ml_client._carregar_tokens("meli_conta_2")["refresh_token"] == "r2"  # uso unico: o novo foi gravado


def test_ml_nao_renova_se_outro_processo_ja_renovou_durante_a_espera(monkeypatch, tmp_path):
    monkeypatch.setattr(token_lock, "tempfile", type("T", (), {"gettempdir": staticmethod(lambda: str(tmp_path))}))
    leituras = iter([_tokens(expirado=True), _tokens(expirado=False)])  # 2a leitura (dentro da trava) ja esta fresca
    monkeypatch.setattr(ml_client, "_carregar_tokens", lambda conta: next(leituras))
    monkeypatch.setattr(ml_client, "_renovar_com_refresh_token", lambda *a: pytest.fail("nao devia renovar de novo"))
    assert MLClient("meli_conta_2", "a", "s")._access_token_valido() == "novo"


def test_shopee_nao_renova_se_outro_processo_ja_renovou(monkeypatch, tmp_path):
    monkeypatch.setattr(token_lock, "tempfile", type("T", (), {"gettempdir": staticmethod(lambda: str(tmp_path))}))
    def tk(expirado):
        return {"access_token": "x", "refresh_token": "r", "shop_id": "9", "expire_in": 14400,
                "obtido_em": time.time() - (20000 if expirado else 5)}
    leituras = iter([tk(True), tk(False)])
    monkeypatch.setattr(shopee_client, "_carregar_tokens", lambda loja: next(leituras))
    monkeypatch.setattr(shopee_client, "_renovar_com_refresh_token", lambda *a, **k: pytest.fail("nao devia renovar"))
    ShopeeClient("shopee_1", "prod", "1", "k")._tokens_validos()


def test_trava_libera_o_arquivo_mesmo_com_erro(monkeypatch, tmp_path):
    monkeypatch.setattr(token_lock, "tempfile", type("T", (), {"gettempdir": staticmethod(lambda: str(tmp_path))}))
    with pytest.raises(RuntimeError):
        with token_lock.trava_renovacao("t"):
            assert token_lock._caminho("t").exists()
            raise RuntimeError("falhou dentro")
    assert not token_lock._caminho("t").exists()


def test_trava_ocupada_segue_sem_ela_depois_do_limite_e_nao_apaga_a_do_outro(monkeypatch, tmp_path):
    monkeypatch.setattr(token_lock, "tempfile", type("T", (), {"gettempdir": staticmethod(lambda: str(tmp_path))}))
    with token_lock.trava_renovacao("t"):
        executou = []
        def outro():
            with token_lock.trava_renovacao("t", espera_maxima=0.3):
                executou.append(True)
        t = threading.Thread(target=outro); t.start(); t.join(5)
        assert executou == [True]
        assert token_lock._caminho("t").exists()  # a trava do primeiro continua de pe


def test_trava_obsoleta_de_processo_morto_e_quebrada(monkeypatch, tmp_path):
    monkeypatch.setattr(token_lock, "tempfile", type("T", (), {"gettempdir": staticmethod(lambda: str(tmp_path))}))
    p = token_lock._caminho("t")
    p.write_text("")
    import os
    os.utime(p, (time.time() - 600, time.time() - 600))
    with token_lock.trava_renovacao("t", espera_maxima=1):
        assert p.exists()
    assert not p.exists()


# ===================================================================== coleta Shopee

def _sm(mid, de, texto=None, tipo="text", ts=0, **conteudo):
    c = dict(conteudo)
    if texto is not None:
        c["text"] = texto
    return {"message_id": mid, "from_id": de, "message_type": tipo, "content": c, "created_timestamp": ts}


CONV = {"conversation_id": 777, "to_id": 4242}


def test_shopee_junta_mensagens_seguidas_do_comprador():
    msgs = [_sm("1", 4242, "tem 36?"), _sm("2", 99, "Temos sim"), _sm("3", 4242, "e 37?"), _sm("4", 4242, "preciso hoje")]
    e = montar_entrada("shopee_1", CONV, msgs)
    assert e.texto_cliente == "e 37?\npreciso hoje"
    assert (e.canal, e.conta, e.ref_externa, e.ultima_msg_id, e.destinatario) == ("shopee", "shopee_1", "777", "4", "4242")
    assert e.contexto["historico"] == [{"de": "cliente", "texto": "tem 36?"}, {"de": "loja", "texto": "Temos sim"}]


def test_shopee_ignora_conversa_ja_respondida():
    assert montar_entrada("s", CONV, [_sm("1", 4242, "oi"), _sm("2", 99, "olá")]) is None
    assert montar_entrada("s", CONV, []) is None


def test_shopee_detecta_foto_e_nao_envia_so_figurinha():
    foto = montar_entrada("s", CONV, [_sm("1", 4242, tipo="image", image_url="u")])
    assert foto.contexto["cliente_enviou_foto"] is True and "foto" in foto.texto_cliente
    assert montar_entrada("s", CONV, [_sm("1", 4242, tipo="sticker")]) is None
    antes = montar_entrada("s", CONV, [_sm("1", 4242, tipo="image", image_url="u"), _sm("2", 99, "mande outra"), _sm("3", 4242, "segue")])
    assert antes.contexto["cliente_enviou_foto"] is True  # a foto veio antes, na mesma conversa


def test_shopee_ids_numericos_e_texto_sao_comparados_como_texto():
    assert montar_entrada("s", {"conversation_id": "7", "to_id": "4242"}, [_sm("1", 4242, "oi")]) is not None


# ===================================================================== coleta ML

def _mm(mid, de, texto="", data="2026-01-01T10:00:00", anexos=None):
    return {"id": mid, "from": {"user_id": de}, "text": texto, "message_date": {"created": data},
            "message_attachments": anexos or []}


def test_ml_mensagem_normal_responde_ao_comprador():
    msgs = [_mm("a", "10", "oi", "2026-01-01T09:00:00"), _mm("b", "77", "olá", "2026-01-01T09:05:00"),
            _mm("c", "10", "cadê meu pedido", "2026-01-01T10:00:00")]
    e = montar_entrada_mensagem("meli_conta_2", "/packs/9/sellers/77", msgs, "77", "")
    assert (e.canal, e.ref_externa, e.ultima_msg_id, e.destinatario) == ("ml_mensagem", "/packs/9/sellers/77", "c", "10")
    assert e.texto_cliente == "cadê meu pedido"


def test_ml_conversa_mediada_vai_para_o_agente_e_exige_o_id():
    msgs = [_mm("a", "10", "o produto veio torto")]
    e = montar_entrada_mensagem("c", "/conversations/55", msgs, "77", "ML_AGENT_1")
    assert e.destinatario == "ML_AGENT_1"
    with pytest.raises(ErroEnvio, match="ML_AGENT_USER_ID"):
        montar_entrada_mensagem("c", "/conversations/55", msgs, "77", "")


def test_ml_ignora_quando_a_ultima_e_do_vendedor_e_le_texto_plain():
    assert montar_entrada_mensagem("c", "/packs/1/sellers/77", [_mm("a", "10", "oi"), _mm("b", "77", "olá", "2026-01-01T11:00:00")], "77", "") is None
    m = _mm("a", "10"); m["text"] = {"plain": "texto em dict"}
    assert montar_entrada_mensagem("c", "/packs/1/sellers/77", [m], "77", "").texto_cliente == "texto em dict"


class MLFalso:
    def __init__(self, perguntas=(), nao_lidas=(), mensagens=None, itens=None):
        self.perguntas, self.nao_lidas = list(perguntas), list(nao_lidas)
        self.mensagens, self.itens = mensagens or {}, itens or {}
        self.pedidos_item, self.enviadas, self.respondidas, self.lidas = [], [], [], []

    def obter_seller_id(self): return 77
    def listar_perguntas_sem_resposta(self): return self.perguntas
    def listar_mensagens_nao_lidas(self): return self.nao_lidas
    def obter_mensagens(self, resource, marcar_lida=False):
        if marcar_lida: self.lidas.append(resource)
        return {"messages": self.mensagens[resource]}
    def obter_item(self, item_id):
        self.pedidos_item.append(item_id)
        if item_id not in self.itens: raise MLApiError("403")
        item = self.itens[item_id]
        return item if isinstance(item, dict) else {"title": item}
    def responder_pergunta(self, qid, texto): self.respondidas.append((qid, texto))
    def enviar_mensagem(self, caminho, dest, texto): self.enviadas.append((caminho, dest, texto))


def test_ml_perguntas_trazem_titulo_do_anuncio_buscado_uma_vez_por_item():
    cli = MLFalso(perguntas=[{"id": 1, "text": "tem 36?", "item_id": "MLB1", "from": {"id": 10}},
                             {"id": 2, "text": "é couro?", "item_id": "MLB1", "from": {"id": 11}}], itens={"MLB1": "Bota Via Marte"})
    es = ColetorML(cli, "meli_conta_2").coletar_perguntas()
    assert [e.contexto["produto"] for e in es] == ["Bota Via Marte"] * 2 and cli.pedidos_item == ["MLB1"]
    assert (es[0].canal, es[0].ref_externa, es[0].ultima_msg_id, es[0].destinatario) == ("ml_pergunta", "1", "1", "10")


def test_ml_pergunta_sem_titulo_ainda_e_coletada():
    cli = MLFalso(perguntas=[{"id": 1, "text": "tem 36?", "item_id": "MLB9", "from": {"id": 10}}])
    (e,) = ColetorML(cli, "c").coletar_perguntas()
    assert "produto" not in e.contexto


def test_ml_coleta_mensagens_via_nao_lidas():
    cli = MLFalso(nao_lidas=[{"resource": "/packs/9/sellers/77", "count": 1}],
                  mensagens={"/packs/9/sellers/77": [_mm("c", "10", "oi")]})
    (e,) = ColetorML(cli, "c").coletar_mensagens()
    assert e.ultima_msg_id == "c"


# ===================================================================== hub (coleta + envio)

class ShopeeFalso:
    def __init__(self, convs=(), mensagens=None, falha_leitura=False):
        self.convs, self.mensagens, self.falha_leitura = list(convs), mensagens or {}, falha_leitura
        self.enviadas, self.lidas = [], []
    def listar_conversas_nao_lidas(self): return self.convs
    def obter_mensagens_conversa(self, cid): return self.mensagens[cid]
    def enviar_mensagem(self, to_id, texto): self.enviadas.append((to_id, texto))
    def marcar_conversa_lida(self, cid, mid):
        if self.falha_leitura: raise RuntimeError("falhou")
        self.lidas.append((cid, mid))


def _hub(shopee=None, ml=None, **env):
    cfg = Config.do_ambiente({"SHOPEE_LOJAS": "shopee_1", "ML_CONTAS": "meli_conta_2", **env})
    def fab_shopee(loja, amb):
        if shopee is None: raise AssertionError("Shopee nao devia ser consultada")
        return shopee
    def fab_ml(conta):
        if ml is None: raise AssertionError("ML nao devia ser consultado")
        return ml
    return Canais(cfg, fabrica_ml=fab_ml, fabrica_shopee=fab_shopee)


def test_coleta_junta_shopee_e_ml():
    sh = ShopeeFalso([CONV], {"777": [_sm("1", 4242, "oi")]})
    ml = MLFalso(perguntas=[{"id": 1, "text": "tem?", "item_id": "", "from": {"id": 10}}])
    coleta = _hub(sh, ml).coletar()
    assert {e.canal for e in coleta.entradas} == {"shopee", "ml_pergunta"} and coleta.erros == []


def test_shopee_desligada_nao_e_consultada_e_o_ml_segue():
    ml = MLFalso(perguntas=[{"id": 1, "text": "tem?", "item_id": "", "from": {"id": 10}}])
    coleta = _hub(shopee=None, ml=ml, SHOPEE_ATIVO="0").coletar()
    assert [e.canal for e in coleta.entradas] == ["ml_pergunta"] and coleta.erros == []


def test_ml_desligado_nao_e_consultado_e_a_shopee_segue():
    sh = ShopeeFalso([CONV], {"777": [_sm("1", 4242, "oi")]})
    coleta = _hub(sh, ml=None, ML_ATIVO="0").coletar()
    assert [e.canal for e in coleta.entradas] == ["shopee"]


def test_erro_em_uma_conta_nao_derruba_as_outras():
    class Quebrado(MLFalso):
        def listar_perguntas_sem_resposta(self): raise MLApiError("401 token")
    sh = ShopeeFalso([CONV], {"777": [_sm("1", 4242, "oi")]})
    coleta = _hub(sh, Quebrado()).coletar()
    assert [e.canal for e in coleta.entradas] == ["shopee"]
    assert len(coleta.erros) == 1 and "meli_conta_2" in coleta.erros[0] and "401" in coleta.erros[0]


def test_conta_sem_credencial_vira_erro_registrado():
    cfg = Config.do_ambiente({"SHOPEE_LOJAS": "shopee_1", "ML_CONTAS": "meli_conta_2", "SHOPEE_ATIVO": "0"})
    def fab_ml(conta): raise KeyError("ML_APP_ID_MELI_CONTA_2")
    coleta = Canais(cfg, fabrica_ml=fab_ml).coletar()
    assert coleta.entradas == [] and "ML_APP_ID_MELI_CONTA_2" in coleta.erros[0]


def _row(canal, **kw):
    base = {"canal": canal, "conta": "x", "ref_externa": "R", "destinatario": "D", "ultima_msg_id": "U"}
    base.update(kw)
    return base


def test_envio_shopee_manda_ao_comprador_e_marca_lida():
    sh = ShopeeFalso()
    _hub(sh).enviar(_row("shopee", ref_externa="777", destinatario="4242", ultima_msg_id="9"), " Olá ")
    assert sh.enviadas == [("4242", "Olá")] and sh.lidas == [("777", "9")]


def test_envio_shopee_ok_mesmo_se_marcar_como_lida_falhar():
    sh = ShopeeFalso(falha_leitura=True)
    _hub(sh).enviar(_row("shopee"), "Olá")
    assert sh.enviadas


def test_envio_pergunta_ml_usa_answers_e_posvenda_usa_destinatario():
    ml = MLFalso(mensagens={"/packs/1/sellers/77": []})
    h = _hub(ml=ml)
    h.enviar(_row("ml_pergunta", ref_externa="55"), "Resposta")
    h.enviar(_row("ml_mensagem", ref_externa="/packs/1/sellers/77", destinatario="10"), "Resposta 2")
    assert ml.respondidas == [("55", "Resposta")]
    assert ml.enviadas == [("/packs/1/sellers/77", "10", "Resposta 2")] and ml.lidas == ["/packs/1/sellers/77"]


def test_envio_recusa_texto_vazio_acima_do_limite_e_canal_desligado_sem_chamar_a_api():
    sh, ml = ShopeeFalso(), MLFalso()
    h = _hub(sh, ml)
    with pytest.raises(ErroEnvio, match="vazio"):
        h.enviar(_row("shopee"), "  ")
    with pytest.raises(ErroEnvio, match="limite"):
        h.enviar(_row("ml_mensagem"), "a" * 351)
    h.enviar(_row("shopee"), "a" * 600)  # no limite exato passa
    with pytest.raises(ErroEnvio, match="desligado"):
        _hub(sh, ml, SHOPEE_ATIVO="0").enviar(_row("shopee"), "oi")
    with pytest.raises(ErroEnvio, match="desligado"):
        _hub(sh, ml, ML_ATIVO="0").enviar(_row("ml_pergunta"), "oi")
    assert len(sh.enviadas) == 1 and ml.respondidas == [] and ml.enviadas == []


def test_falha_da_api_no_envio_vira_erroenvio():
    class Falha(ShopeeFalso):
        def enviar_mensagem(self, to_id, texto): raise ShopeeApiError("error_server")
    with pytest.raises(ErroEnvio, match="error_server"):
        _hub(Falha()).enviar(_row("shopee"), "oi")


def test_config_contas_e_ambiente():
    c = Config.do_ambiente({})
    assert c.shopee_lojas == ("shopee_1", "shopee_2") and len(c.ml_contas) == 4 and c.shopee_ambiente == "prod"
    c = Config.do_ambiente({"ML_CONTAS": "meli_conta_2, meli_conta_3", "SHOPEE_LOJAS": "shopee_1", "SHOPEE_AMBIENTE": "test"})
    assert c.ml_contas == ("meli_conta_2", "meli_conta_3") and c.shopee_ambiente == "test"


ITEM_COMPLETO = {
    "title": "Coturno Dakota D2441",
    "attributes": [
        {"id": "MATERIAL", "name": "Material do exterior", "value_name": "Couro"},
        {"id": "HEEL", "name": "Altura do salto", "value_name": "4 cm"},
        {"id": "X", "name": "Sem valor", "value_name": None},
    ],
    "variations": [
        {"available_quantity": 7777, "attribute_combinations": [{"name": "Tamanho", "value_name": "36"}, {"name": "Cor", "value_name": "Preto"}]},
        {"available_quantity": 0, "attribute_combinations": [{"name": "Tamanho", "value_name": "37"}, {"name": "Cor", "value_name": "Preto"}]},
        {"available_quantity": 8888, "attribute_combinations": [{"name": "Tamanho", "value_name": "38"}, {"name": "Cor", "value_name": "Preto"}]},
    ],
}


def test_ml_pergunta_traz_ficha_tecnica_e_so_variacoes_com_estoque_sem_quantidade():
    cli = MLFalso(perguntas=[{"id": 1, "text": "é couro?", "item_id": "MLB1", "from": {"id": 10}}], itens={"MLB1": ITEM_COMPLETO})
    (e,) = ColetorML(cli, "c").coletar_perguntas()
    ficha = e.contexto["ficha"]
    assert "Material do exterior: Couro" in ficha and "Altura do salto: 4 cm" in ficha
    assert not any("Sem valor" in l for l in ficha)
    assert ficha[-1] == "Variacoes com estoque: Tamanho: 36 / Cor: Preto; Tamanho: 38 / Cor: Preto"
    assert "7777" not in " ".join(ficha) and "8888" not in " ".join(ficha)  # nunca a quantidade


def test_ficha_sem_variacoes_so_informa_se_ha_estoque_e_sem_dados_nao_inventa_nada():
    from atendimento.canais.mercadolivre import ficha_do_item

    assert ficha_do_item({"available_quantity": 5}) == ["Estoque: disponivel"]
    assert ficha_do_item({"available_quantity": 0}) == ["Estoque: indisponivel"]
    assert ficha_do_item({"title": "x"}) == []
    # variacoes sem o campo de quantidade: nao da pra afirmar nada sobre estoque
    assert ficha_do_item({"variations": [{"attribute_combinations": [{"name": "Tamanho", "value_name": "36"}]}]}) == []
    assert ficha_do_item({"variations": [{"available_quantity": 0, "attribute_combinations": [{"name": "T", "value_name": "1"}]}]}) == ["Variacoes com estoque: nenhuma"]


def test_ml_ficha_e_item_ficam_em_cache_e_erro_do_anuncio_nao_cacheia():
    cli = MLFalso(perguntas=[{"id": 1, "text": "a", "item_id": "MLB9", "from": {"id": 1}},
                             {"id": 2, "text": "b", "item_id": "MLB9", "from": {"id": 2}}])
    ColetorML(cli, "c").coletar_perguntas()
    assert cli.pedidos_item == ["MLB9", "MLB9"]  # falhou nas duas: tenta de novo, nao guarda o erro


def test_ml_pergunta_traz_item_id_e_descricao_do_anuncio_e_falha_na_descricao_nao_derruba():
    class ComDescricao(MLFalso):
        def obter_descricao(self, item_id):
            return "Coturno em couro legítimo.\n\n  Forro  macio."

    cli = ComDescricao(perguntas=[{"id": 1, "text": "é couro?", "item_id": "MLB1", "from": {"id": 10}}], itens={"MLB1": ITEM_COMPLETO})
    (e,) = ColetorML(cli, "c").coletar_perguntas()
    assert e.contexto["item_id"] == "MLB1" and e.contexto["descricao"] == "Coturno em couro legítimo. Forro macio."

    class Quebra(MLFalso):
        def obter_descricao(self, item_id):
            raise MLApiError("500")

    cli = Quebra(perguntas=[{"id": 1, "text": "é couro?", "item_id": "MLB1", "from": {"id": 10}}], itens={"MLB1": ITEM_COMPLETO})
    (e,) = ColetorML(cli, "c").coletar_perguntas()
    assert e.contexto["item_id"] == "MLB1" and "descricao" not in e.contexto and e.contexto["produto"]


def test_ml_pergunta_traz_foto_link_e_hora_de_recebimento_em_utc():
    item = {**ITEM_COMPLETO, "permalink": "https://produto.mercadolivre.com.br/MLB-1",
            "pictures": [{"secure_url": "https://http2.mlstatic.com/D_1.jpg"}]}
    cli = MLFalso(perguntas=[{"id": 1, "text": "é couro?", "item_id": "MLB1", "from": {"id": 10},
                              "date_created": "2026-12-12T15:30:11.000-04:00"}], itens={"MLB1": item})
    (e,) = ColetorML(cli, "c").coletar_perguntas()
    assert e.contexto["foto"] == "https://http2.mlstatic.com/D_1.jpg" and e.contexto["link"].startswith("https://produto")
    assert e.contexto["recebida_em"] == "2026-12-12T19:30:11+00:00"


def test_foto_usa_miniatura_quando_nao_ha_pictures_e_troca_http_por_https():
    from atendimento.canais.mercadolivre import foto_e_link

    assert foto_e_link({"thumbnail": "http://x/y.jpg"}) == {"foto": "https://x/y.jpg"}
    assert foto_e_link({}) == {}


def test_para_iso_utc_aceita_iso_sem_fuso_epoch_e_lixo():
    from atendimento.prazo import horas_desde, para_iso_utc, vencida

    assert para_iso_utc("2026-01-01T10:00:00") == "2026-01-01T13:00:00+00:00"  # sem fuso = Brasilia
    assert para_iso_utc(1767268800) == "2026-01-01T12:00:00+00:00" and para_iso_utc(1767268800000) == "2026-01-01T12:00:00+00:00"
    assert para_iso_utc("") == para_iso_utc("abc") == para_iso_utc(None) == ""
    assert horas_desde("") is None and vencida("", 24) is False


def test_para_iso_utc_aceita_fracao_de_segundo_de_9_digitos_do_ml_e_fracoes_curtas():
    from atendimento.prazo import para_iso_utc

    assert para_iso_utc("2026-07-16T18:34:26.500653575-04:00") == "2026-07-16T22:34:26.500653+00:00"
    assert para_iso_utc("2026-07-21T22:30:54.80678102-04:00") == "2026-07-22T02:30:54.806781+00:00"
    assert para_iso_utc("2026-12-12T15:30:11.5Z") == "2026-12-12T15:30:11.500000+00:00"
    assert para_iso_utc("2026-12-12T15:30:11.000-04:00") == "2026-12-12T19:30:11+00:00"


# ===================================================================== produto, foto e rastreio

def test_shopee_cartao_de_rastreio_traz_foto_e_entrega_para_o_agente():
    cartao = _sm("5", 99, tipo="logistics_card", ts=0, common_info={"item_image": ["br-1-abc,br-1-def"]},
                 logistic_tracking_info={"latest_tracking_info": "Pedido em trânsito para CURITIBA/PR",
                                         "latest_tracking_time": 1767225600, "estimate_delivery_time": 1767571200})
    e = montar_entrada("s", CONV, [cartao, _sm("6", 4242, "cadê meu pedido?")])
    assert e.contexto["foto"] == "https://down-br.img.susercontent.com/file/br-1-abc"
    assert e.contexto["entrega"] == {"ultima_atualizacao": "Pedido em trânsito para CURITIBA/PR", "em": "31/12/2025", "previsao": "04/01/2026"}
    assert "logistics" not in e.texto_cliente and e.texto_cliente == "cadê meu pedido?"


def test_shopee_cartao_de_produto_e_pedido_viram_item_e_pedido():
    c = montar_entrada("s", CONV, [_sm("1", 4242, tipo="item", item_id=55, shop_id=9), _sm("2", 4242, tipo="order", order_sn="SN1"),
                                   _sm("3", 4242, "oi")])
    assert (c.contexto["item_id"], c.contexto["shop_id"], c.contexto["order_sn"]) == ("55", "9", "SN1")


class ShopeeComProdutos:
    def __init__(self, convs, mensagens, anuncios=None, pedidos=None):
        self.convs, self.msgs, self.anuncios, self.pedidos, self.consultas = convs, mensagens, anuncios or {}, pedidos or {}, []

    def listar_conversas_nao_lidas(self): return self.convs
    def obter_mensagens_conversa(self, cid): return self.msgs[cid]
    def obter_anuncio_basico(self, item_id):
        self.consultas.append(item_id)
        if item_id not in self.anuncios: raise ShopeeApiError("nao achei")
        return self.anuncios[item_id]
    def obter_detalhe_pedido(self, sn): return {"response": {"order_list": [{"item_list": self.pedidos.get(sn, [])}]}}


def test_shopee_coletor_completa_produto_foto_e_link_do_anuncio_e_guarda_na_memoria():
    from atendimento.canais.shopee import ColetorShopee

    cli = ShopeeComProdutos([{"conversation_id": 1, "to_id": 7}, {"conversation_id": 2, "to_id": 8}],
                            {"1": [_sm("1", 7, tipo="item", item_id=55, shop_id=9), _sm("2", 7, "tem 36?")],
                             "2": [_sm("3", 8, tipo="order", order_sn="SN1"), _sm("4", 8, "tem 37?")]},
                            anuncios={"55": {"item_name": "Bota Dakota", "image": {"image_url_list": ["br-9-x"]}}},
                            pedidos={"SN1": [{"item_id": 55}]})
    e1, e2 = ColetorShopee(cli, "shopee_1").coletar()
    assert e1.contexto["produto"] == "Bota Dakota" and e1.contexto["foto"].endswith("/br-9-x")
    assert e1.contexto["link"] == "https://shopee.com.br/product/9/55" and e1.contexto["item_id"] == "55"
    assert e2.contexto["produto"] == "Bota Dakota" and "order_sn" not in e2.contexto and "shop_id" not in e2.contexto
    assert cli.consultas == ["55"]  # o mesmo anuncio nao e buscado de novo


def test_shopee_coletor_sem_o_anuncio_ainda_coleta_a_mensagem():
    from atendimento.canais.shopee import ColetorShopee

    cli = ShopeeComProdutos([{"conversation_id": 1, "to_id": 7}], {"1": [_sm("1", 7, tipo="item", item_id=1, shop_id=9), _sm("2", 7, "oi?")]})
    (e,) = ColetorShopee(cli, "s").coletar()
    assert "produto" not in e.contexto and e.texto_cliente == "oi?"


class MLComPedido(MLFalso):
    def obter_pack(self, pid): return {"orders": [{"id": 5}], "shipment": {"id": 8}}
    def obter_pedido(self, oid): return {"order_items": [{"item": {"id": "MLB1", "title": "Bota"}}], "shipping": {"id": 8}}
    def obter_envio(self, eid): return {"status": "shipped", "shipping_option": {"estimated_delivery_final": {"date": "2026-12-20T00:00:00.000-03:00"}}}


def test_ml_posvenda_traz_produto_foto_e_situacao_do_envio():
    cli = MLComPedido(nao_lidas=[{"resource": "/packs/9/sellers/77", "count": 1}],
                      mensagens={"/packs/9/sellers/77": [_mm("c", "10", "cadê meu pedido?")]},
                      itens={"MLB1": {"title": "Bota Via Marte", "permalink": "https://ml/p", "pictures": [{"secure_url": "https://ml/f.jpg"}]}})
    (e,) = ColetorML(cli, "c").coletar_mensagens()
    assert e.contexto["produto"] == "Bota Via Marte" and e.contexto["foto"] == "https://ml/f.jpg" and e.contexto["link"] == "https://ml/p"
    assert e.contexto["entrega"] == {"ultima_atualizacao": "Envio em trânsito", "previsao": "20/12/2026"}


def test_ml_posvenda_guarda_a_compra_por_alguns_minutos_e_falha_nao_derruba_a_coleta():
    cli = MLComPedido(nao_lidas=[{"resource": "/packs/9/sellers/77", "count": 1}], mensagens={"/packs/9/sellers/77": [_mm("c", "10", "oi")]},
                      itens={"MLB1": "Bota"})
    coletor = ColetorML(cli, "c")
    coletor.coletar_mensagens(), coletor.coletar_mensagens()
    assert cli.pedidos_item == ["MLB1"]  # 2 ciclos, 1 consulta so

    class SemPack(MLComPedido):  # pedido unico: /packs/{numero} da 404 e o numero e o do proprio pedido
        def obter_pack(self, pid): raise MLApiError("404 pack_not_found")
        def obter_pedido(self, oid):
            assert oid == "9"
            return super().obter_pedido(oid)

    (e,) = ColetorML(SemPack(nao_lidas=cli.nao_lidas, mensagens=cli.mensagens, itens={"MLB1": "Bota"}), "c").coletar_mensagens()
    assert e.contexto["produto"] == "Bota" and e.contexto["entrega"]["ultima_atualizacao"] == "Envio em trânsito"

    class Quebrado(MLComPedido):
        def obter_pedido(self, oid): raise MLApiError("500")

    (e,) = ColetorML(Quebrado(nao_lidas=cli.nao_lidas, mensagens=cli.mensagens), "c").coletar_mensagens()
    assert "produto" not in e.contexto and e.texto_cliente == "oi"


def test_shopee_sem_cartao_usa_o_pedido_mais_recente_do_comprador():
    from atendimento.canais.shopee import ColetorShopee

    class Cli(ShopeeComProdutos):
        listas = 0
        def obter_lista_pedidos(self, ini, fim, cursor="", time_range_field="x"):
            Cli.listas += 1
            assert time_range_field == "create_time" and fim - ini <= 15 * 86400
            return {"response": {"order_list": [{"order_sn": "A"}, {"order_sn": "B"}], "more": False}}
        def obter_pedidos_detalhados(self, sns):
            return [{"buyer_user_id": 7, "create_time": 100, "order_status": "COMPLETED", "item_list": [{"item_id": 1}]},
                    {"buyer_user_id": 7, "create_time": 200, "order_status": "SHIPPED", "item_list": [{"item_id": 55}]},
                    {"buyer_user_id": 9, "create_time": 50, "order_status": "SHIPPED", "item_list": []}]

    cli = Cli([{"conversation_id": 1, "to_id": 7, "shop_id": 9}, {"conversation_id": 2, "to_id": 8, "shop_id": 9}],
              {"1": [_sm("1", 7, "cadê?")], "2": [_sm("2", 8, "oi")]},
              anuncios={"55": {"item_name": "Bota Dakota", "image": {"image_url_list": ["br-9-x"]}}})
    e1, e2 = ColetorShopee(cli, "s").coletar()
    assert e1.contexto["produto"] == "Bota Dakota" and e1.contexto["link"] == "https://shopee.com.br/product/9/55"
    assert e1.contexto["entrega"] == {"ultima_atualizacao": "Pedido enviado"}
    assert "produto" not in e2.contexto and Cli.listas == 1  # lista de pedidos buscada uma vez para as duas conversas
