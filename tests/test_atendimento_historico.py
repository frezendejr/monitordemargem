import json
from types import SimpleNamespace

from atendimento.cerebro import Cerebro, montar_mensagem
from atendimento.config import Config
from atendimento.historico import (
    Par, Relatorio, aprender, mais_parecidos, pares_de_conversa_shopee, pares_de_perguntas_ml, validar_exemplo,
)
from atendimento.repositorio import RepoMemoria


def _m(de, texto, ts, source="android", tipo="text"):
    return {"from_id": de, "message_type": tipo, "content": {"text": texto}, "created_timestamp": ts, "source": source}


CONV = {"to_id": 10, "conversation_id": "c1"}


def test_shopee_pares_juntam_mensagens_seguidas_e_ignoram_automaticas_e_sem_resposta():
    msgs = [
        _m(10, "oi", 1), _m(10, "tem o 36?", 2),
        _m(99, "Resposta automática da loja", 3, source="server"),
        _m(99, "Olá! Tem sim.", 4), _m(99, "Pode comprar.", 5),
        _m(10, "obrigada", 6),
        _m(10, "e o 40?", 7),  # sem resposta da loja: nao vira par
    ]
    pares = pares_de_conversa_shopee(CONV, msgs)
    assert [(p.pergunta, p.resposta) for p in pares] == [("oi tem o 36?", "Olá! Tem sim. Pode comprar.")]
    assert pares[0].familia == "shopee"


def test_shopee_resposta_da_loja_sem_pergunta_antes_e_robo_openapi_nao_contam():
    msgs = [_m(99, "Bem-vindo!", 1), _m(10, "preço?", 2), _m(99, "enviado pelo robo", 3, source="openapi")]
    assert pares_de_conversa_shopee(CONV, msgs) == []
    assert pares_de_conversa_shopee({"conversation_id": "x"}, msgs) == []


def test_ml_pares_usam_so_respondidas_ativas_e_trazem_o_titulo():
    qs = [
        {"text": "é couro?", "item_id": "MLB1", "answer": {"text": "Sim, couro.", "status": "ACTIVE"}},
        {"text": "x", "item_id": "MLB1", "answer": {"text": "y", "status": "DELETED"}},
        {"text": "sem resposta", "item_id": "MLB1", "answer": None},
        {"text": "apagada", "item_id": "MLB1", "deleted_from_listing": True, "answer": {"text": "ok", "status": "ACTIVE"}},
    ]
    (p,) = pares_de_perguntas_ml(qs, lambda i: "Coturno Dakota")
    assert (p.familia, p.pergunta, p.resposta, p.produto) == ("ml", "é couro?", "Sim, couro.", "Coturno Dakota")


def test_validacao_barra_dado_pessoal_link_promessa_e_vazio():
    assert validar_exemplo("shopee", "tem 36?", "Olá, tem sim o número 36.") is None
    assert validar_exemplo("ml", "tem 36?", "") == "vazia"
    assert validar_exemplo("ml", "tem 36?", "Me chama no 48999665790") == "dado_pessoal"
    assert validar_exemplo("ml", "tem 36?", "veja em https://x.com") == "dado_pessoal"
    assert validar_exemplo("ml", "tem 36?", "x" * 601) == "longa"


class ClaudeFalso:
    """Devolve a curadoria combinada; registra o que recebeu."""
    def __init__(self, decisoes):
        self.decisoes, self.recebido = decisoes, []
        self.messages = SimpleNamespace(create=self._criar)

    def _criar(self, **kw):
        self.recebido.append(kw["messages"][0]["content"])
        itens = [{"id": i, **d} for i, d in enumerate(self.decisoes[: len(self.recebido[-1].split("<par id=")) - 1])]
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps({"itens": itens}))], stop_reason="end_turn")


def _ok(cat, p, r):
    return {"aproveitar": True, "motivo_descarte": "", "categoria": cat, "pergunta": p, "resposta": r}


def _no(motivo):
    return {"aproveitar": False, "motivo_descarte": motivo, "categoria": "outro", "pergunta": "", "resposta": ""}


def test_aprender_grava_so_o_aprovado_como_aprovado_e_nao_duplica():
    repo = RepoMemoria()
    pares = [Par("ml", "é couro?", "Sim.", "Coturno"), Par("ml", "seu pedido?", "Foi enviado hoje."),
             Par("shopee", "chama no zap", "Chama 48 9"), Par("shopee", "tem 36?", "Tem sim, número 36 disponível.")]
    cli = ClaudeFalso([_ok("pre_venda_material", "é couro?", "Sim, é de couro legítimo."), _no("especifica"),
                       _ok("pre_venda_numeracao", "chama no zap", "Me chama no 48999665790"),
                       _ok("pre_venda_numeracao", "tem 36?", "Tem sim, número 36 disponível.")])
    rel = aprender(repo, cli, "m", pares)
    assert rel.gravados == {"ml": 1, "shopee": 1}
    assert rel.descartados["claude_especifica"] == 1 and rel.descartados["dado_pessoal"] == 1
    ex = [e for e in repo.exemplos if e["origem"] == "aprovado"]
    assert {(e["canal"], e["pergunta"]) for e in ex} == {("ml", "é couro? (Coturno)"), ("shopee", "tem 36?")}
    # rodar de novo com os mesmos pares nao duplica
    aprender(repo, cli, "m", pares[:1] + pares[3:])
    assert len([e for e in repo.exemplos if e["origem"] == "aprovado"]) == 2


def test_aprender_simular_nao_grava_e_categoria_outro_e_resposta_repetida_sao_barradas():
    repo = RepoMemoria()
    pares = [Par("ml", f"pergunta {i}", "Nossos produtos são originais.") for i in range(4)] + [Par("ml", "mistério", "talvez")]
    cli = ClaudeFalso([_ok("pre_venda_material", f"pergunta {i}", "Nossos produtos são originais.") for i in range(4)] + [_ok("outro", "mistério", "talvez")])
    rel = aprender(repo, cli, "m", pares, simular=True)
    assert repo.contar_exemplos("aprovado") == 0 and rel.gravados == {}
    assert rel.aprovados["ml"] == 2 and rel.descartados["resposta_repetida"] == 2 and rel.descartados["sem_categoria"] == 1


def test_aprender_erro_do_claude_so_pula_o_lote():
    class Quebrado:
        messages = SimpleNamespace(create=lambda **kw: (_ for _ in ()).throw(RuntimeError("limite")))

    rel = aprender(RepoMemoria(), Quebrado(), "m", [Par("ml", "a", "b")])
    assert rel.erros and not rel.aprovados


def test_mais_parecidos_ordena_por_semelhanca_e_ignora_o_que_nao_tem_nada_a_ver():
    ex = [{"pergunta": "Tem zíper ou só cadarço? (coturno Dakota)", "resposta": "zíper"},
          {"pergunta": "Quantos cm é o salto?", "resposta": "8 cm"},
          {"pergunta": "Obrigada!", "resposta": "disponha"}]
    assert [e["resposta"] for e in mais_parecidos(ex, "O coturno tem zíper?")] == ["zíper"]
    assert mais_parecidos(ex, "qual a altura do salto desse?")[0]["resposta"] == "8 cm"
    assert mais_parecidos(ex, "xyz") == [] and mais_parecidos(ex, "") == []


def test_mensagem_ao_claude_traz_exemplos_parecidos_e_o_cerebro_os_busca_do_repo():
    msg = montar_mensagem("ml_pergunta", {}, "é couro?", [{"pergunta": "É couro? (Bota)", "resposta": "Sim, couro."}])
    assert "<exemplos_parecidos>" in msg and "Sim, couro." in msg
    assert "exemplos_parecidos" not in montar_mensagem("ml_pergunta", {}, "oi")

    repo = RepoMemoria()
    repo.inserir_exemplo("pre_venda_material", "ml", "A palmilha é removível?", "Sim, a palmilha é removível.", "aprovado")
    enviados = []

    class Cli:
        messages = SimpleNamespace(create=lambda **kw: enviados.append(kw) or SimpleNamespace(
            stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(
                {"categoria": "pre_venda_material", "resposta": "Sim.", "confianca": 0.9, "nota_interna": ""}))]))

    Cerebro(Config(), repo, cliente=Cli(), regras="r").analisar("ml_pergunta", {}, "a palmilha é removivel?")
    assert "Sim, a palmilha é removível." in enviados[0]["messages"][0]["content"]
