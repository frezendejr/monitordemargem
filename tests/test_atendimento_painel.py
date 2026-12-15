import sys
import types

import pytest

from atendimento import painel_servico as srv
from atendimento.auth import (
    BLOQUEIO_S, MAX_ERROS, LimiteTentativas, LoginBloqueado, SenhaFraca, autenticar, hash_senha,
    normalizar_telefone, verificar_senha,
)
from atendimento.canais.base import Coleta
from atendimento.cerebro import Analise
from atendimento.ciclo import executar_ciclo
from atendimento.config import Config
from atendimento.modelos import LIMITE_CARACTERES
from atendimento.notificacao import NotificadorWhatsApp, SemDestinatario, montar_texto
from atendimento.repositorio import RepoMemoria
from criar_usuario_atendimento import criar_usuario

RAPIDO = 1000  # iteracoes baixas so para os testes ficarem rapidos
CFG = Config.do_ambiente({})


def repo_com_usuario(senha="senha-boa-123", ativo=True):
    repo = RepoMemoria()
    repo.salvar_usuario("maria", "Maria", hash_senha(senha, iteracoes=RAPIDO), "5511912345678", True)
    repo.usuarios["maria"]["ativo"] = ativo
    return repo


# ================================================================= senha e login

def test_hash_nao_guarda_a_senha_e_usa_sal_diferente():
    a, b = hash_senha("senha-boa-123", iteracoes=RAPIDO), hash_senha("senha-boa-123", iteracoes=RAPIDO)
    assert a != b and "senha-boa-123" not in a and a.startswith("pbkdf2_sha256$1000$")
    assert verificar_senha("senha-boa-123", a) and verificar_senha("senha-boa-123", b)


def test_senha_errada_ou_hash_invalido_nao_passa():
    h = hash_senha("senha-boa-123", iteracoes=RAPIDO)
    assert not verificar_senha("outra-senha", h)
    for ruim in ("", "lixo", "md5$1$a$b", "pbkdf2_sha256$x$a$b", None):
        assert verificar_senha("senha-boa-123", ruim) is False


def test_senha_curta_e_recusada():
    with pytest.raises(SenhaFraca):
        hash_senha("curta")


def test_login_correto_devolve_usuario_sem_o_hash():
    u = autenticar(repo_com_usuario(), " Maria ", "senha-boa-123", LimiteTentativas())
    assert u["usuario"] == "maria" and u["nome"] == "Maria" and "senha_hash" not in u


@pytest.mark.parametrize("usuario,senha", [("maria", "errada"), ("naoexiste", "senha-boa-123"), ("", "x"), ("maria", "")])
def test_login_invalido_devolve_none(usuario, senha):
    assert autenticar(repo_com_usuario(), usuario, senha, LimiteTentativas()) is None


def test_usuario_desativado_nao_entra_mesmo_com_senha_certa():
    assert autenticar(repo_com_usuario(ativo=False), "maria", "senha-boa-123", LimiteTentativas()) is None


def test_bloqueio_depois_de_varios_erros_vale_ate_para_a_senha_certa_e_expira():
    t = [0.0]
    lim, repo = LimiteTentativas(relogio=lambda: t[0]), repo_com_usuario()
    for _ in range(MAX_ERROS):
        assert autenticar(repo, "maria", "errada", lim) is None
    with pytest.raises(LoginBloqueado):
        autenticar(repo, "maria", "senha-boa-123", lim)
    t[0] += BLOQUEIO_S + 1
    assert autenticar(repo, "maria", "senha-boa-123", lim)["usuario"] == "maria"


def test_acerto_zera_a_contagem_de_erros():
    lim, repo = LimiteTentativas(), repo_com_usuario()
    for _ in range(MAX_ERROS - 1):
        autenticar(repo, "maria", "errada", lim)
    assert autenticar(repo, "maria", "senha-boa-123", lim)
    for _ in range(MAX_ERROS - 1):
        assert autenticar(repo, "maria", "errada", lim) is None  # nao bloqueou: a contagem recomecou


@pytest.mark.parametrize("entrada,esperado", [
    ("(11) 91234-5678", "5511912345678"), ("11912345678", "5511912345678"), ("+55 11 91234-5678", "5511912345678"),
    ("1134567890", "551134567890"), ("", None), (None, None), ("12345", None), ("abc", None),
])
def test_normalizar_telefone(entrada, esperado):
    assert normalizar_telefone(entrada) == esperado


# ================================================================= acoes (acesso negado sem login)

def msg(repo, status="pendente", canal="shopee", categoria="pre_venda_numeracao", rascunho="Temos do 34 ao 40."):
    i = repo.inserir_mensagem({"canal": canal, "conta": "shopee_1", "ref_externa": "R", "ultima_msg_id": f"u{len(repo.mensagens)}",
                               "destinatario": "D", "texto_cliente": "tem 36?", "categoria": categoria,
                               "categoria_sugerida": categoria, "rascunho": rascunho, "confianca": 0.7})
    if status != "pendente":
        repo.atualizar_mensagem(i, status=status)
    return i


USER = {"usuario": "maria", "nome": "Maria"}


@pytest.mark.parametrize("sem_login", [None, {}, {"usuario": ""}, {"nome": "x"}])
def test_sem_login_toda_acao_e_negada_com_403_e_nada_muda(sem_login):
    repo = RepoMemoria()
    i = msg(repo)
    chamadas = [
        lambda: srv.aprovar(repo, sem_login, i, "oi", "outro"), lambda: srv.descartar(repo, sem_login, i),
        lambda: srv.voltar_para_revisar(repo, sem_login, "agradecimento"), lambda: srv.resumo_treino(repo, sem_login, CFG),
        lambda: srv.historico(repo, sem_login), lambda: srv.fila(repo, sem_login),
    ]
    for chamada in chamadas:
        with pytest.raises(srv.AcessoNegado) as e:
            chamada()
        assert e.value.status_http == 403
    assert repo.obter_mensagem(i)["status"] == "pendente"


def test_aprovar_sem_mudar_nada_nao_conta_como_edicao():
    repo = RepoMemoria()
    i = msg(repo)
    srv.aprovar(repo, USER, i, "Temos do 34 ao 40.", "pre_venda_numeracao")
    m = repo.obter_mensagem(i)
    assert (m["status"], m["resposta_final"], m["editada"]) == ("aprovada", "Temos do 34 ao 40.", False)
    assert m["contexto"]["agente"]["aprovado_por"] == "maria"


def test_aprovar_com_texto_ou_categoria_mudados_marca_editada():
    repo = RepoMemoria()
    a, b = msg(repo), msg(repo)
    srv.aprovar(repo, USER, a, "Temos do 34 ao 41.", "pre_venda_numeracao")
    srv.aprovar(repo, USER, b, "Temos do 34 ao 40.", "pre_venda_outros")
    assert repo.obter_mensagem(a)["editada"] and repo.obter_mensagem(b)["editada"]
    assert repo.obter_mensagem(b)["categoria"] == "pre_venda_outros"
    assert repo.obter_mensagem(b)["categoria_sugerida"] == "pre_venda_numeracao"  # o que o Claude disse nao se perde


def test_aprovar_recusa_texto_vazio_acima_do_limite_categoria_invalida_e_ja_resolvida():
    repo = RepoMemoria()
    i = msg(repo, canal="ml_mensagem")
    with pytest.raises(srv.ErroAcao, match="vazia"):
        srv.aprovar(repo, USER, i, "   ", "outro")
    with pytest.raises(srv.ErroAcao, match="limite"):
        srv.aprovar(repo, USER, i, "a" * (LIMITE_CARACTERES["ml_mensagem"] + 1), "outro")
    with pytest.raises(srv.ErroAcao, match="Categoria"):
        srv.aprovar(repo, USER, i, "ok", "inventada")
    with pytest.raises(srv.ErroAcao, match="nao encontrada"):
        srv.aprovar(repo, USER, 999, "ok", "outro")
    srv.aprovar(repo, USER, i, "ok", "outro")
    with pytest.raises(srv.ErroAcao, match="ja foi resolvida"):
        srv.aprovar(repo, USER, i, "ok de novo", "outro")


def test_mensagem_com_erro_pode_ser_reaprovada_e_limpa_o_erro():
    repo = RepoMemoria()
    i = msg(repo, status="erro")
    repo.atualizar_mensagem(i, erro="token expirado")
    srv.aprovar(repo, USER, i, "Temos do 34 ao 40.", "pre_venda_numeracao")
    m = repo.obter_mensagem(i)
    assert m["status"] == "aprovada" and m["erro"] is None


def test_descartar_e_voltar_para_revisar():
    repo = RepoMemoria()
    i = msg(repo)
    srv.descartar(repo, USER, i)
    m = repo.obter_mensagem(i)
    assert m["status"] == "descartada" and m["resolvido_em"] and m["contexto"]["agente"]["descartado_por"] == "maria"
    repo.definir_modo("agradecimento", "auto")
    srv.voltar_para_revisar(repo, USER, "agradecimento")
    assert repo.obter_modos()["agradecimento"] == "revisar"
    srv.voltar_para_revisar(repo, USER, "outro")  # no-op, nao levanta


def test_resumo_treino_e_historico():
    repo = RepoMemoria()
    for k in range(3):
        i = msg(repo)
        repo.atualizar_mensagem(i, status="enviada", editada=(k == 2))
    linhas = {l["categoria"]: l for l in srv.resumo_treino(repo, USER, CFG)}
    n = linhas["pre_venda_numeracao"]
    assert (n["revisoes"], n["sem_edicao"], n["faltam"], round(n["taxa"], 2)) == (3, 2, 7, 0.67)
    assert linhas["outro"]["promovivel"] is False and linhas["agradecimento"]["taxa"] is None
    ids = [m["id"] for m in srv.historico(repo, USER)]
    assert ids == sorted(ids, reverse=True)  # mais recentes primeiro


def test_avisos_do_texto_nao_bloqueiam_mas_alertam():
    assert srv.avisos_do_texto("Temos do 34 ao 40.", "shopee") == []
    avisos = srv.avisos_do_texto("Sai por R$ 50, chame no WhatsApp", "shopee")
    assert any("preco" in a for a in avisos) and any("fora da plataforma" in a for a in avisos)
    assert any("limite" in a for a in srv.avisos_do_texto("a" * 400, "ml_mensagem"))


# ================================================================= aprovacao -> envio pelo robo

class CanaisFalso:
    def __init__(self):
        self.enviadas = []

    def coletar(self):
        return Coleta()

    def enviar(self, m, texto):
        self.enviadas.append((m["canal"], texto))


class CerebroFalso:
    def analisar(self, *a):
        return Analise("outro", "", 0.0, "", ())


def test_aprovacao_no_painel_vira_envio_exemplo_e_conta_para_a_promocao():
    repo, canais = RepoMemoria(), CanaisFalso()
    i = msg(repo)
    srv.aprovar(repo, USER, i, "Temos do 34 ao 41, é só escolher.", "pre_venda_numeracao")
    executar_ciclo(CFG, repo, canais, CerebroFalso())
    m = repo.obter_mensagem(i)
    assert canais.enviadas == [("shopee", "Temos do 34 ao 41, é só escolher.")] and m["status"] == "enviada"
    assert [e["origem"] for e in repo.exemplos] == ["editado"]
    assert repo.contagens_treino()["pre_venda_numeracao"] == {"revisoes": 1, "sem_edicao": 0}


# ================================================================= aviso no celular

PEND = [{"status": "pendente", "texto_cliente": "SEGREDO-DO-CLIENTE", "id": 1}, {"status": "erro", "id": 2}]


def test_texto_do_aviso_so_tem_quantidade_e_link():
    t = montar_texto(PEND, "https://painel.exemplo")
    assert "1 mensagem(ns)" in t and "1 resposta(s) com erro" in t and "https://painel.exemplo" in t
    assert "SEGREDO-DO-CLIENTE" not in t
    assert "http" not in montar_texto(PEND[:1], None)


def test_aviso_vai_para_quem_tem_telefone_e_aviso_ligado():
    repo, enviados = RepoMemoria(), []
    repo.salvar_usuario("ana", "Ana", "h", "5511900000001", True)
    repo.salvar_usuario("bia", "Bia", "h", "5511900000002", False)   # aviso desligado
    repo.salvar_usuario("caio", "Caio", "h", None, True)             # sem telefone
    repo.salvar_usuario("duda", "Duda", "h", "5511900000004", True)
    repo.desativar_usuario("duda")                                    # inativa
    NotificadorWhatsApp(repo, "https://p", enviar=lambda tel, txt: enviados.append(tel)).avisar(PEND)
    assert enviados == ["5511900000001"]


def test_sem_destinatario_levanta():
    with pytest.raises(SemDestinatario):
        NotificadorWhatsApp(RepoMemoria(), enviar=lambda *a: None).avisar(PEND)


def test_um_numero_com_problema_nao_impede_os_outros_mas_tudo_falhando_levanta():
    repo = RepoMemoria()
    repo.salvar_usuario("ana", "Ana", "h", "1", True)
    repo.salvar_usuario("bia", "Bia", "h", "2", True)
    ok = []
    def parcial(tel, txt):
        if tel == "1":
            raise ConnectionError("sem rede")
        ok.append(tel)
    NotificadorWhatsApp(repo, enviar=parcial).avisar(PEND)
    assert ok == ["2"]
    def tudo_falha(tel, txt):
        raise ConnectionError("sem rede")
    with pytest.raises(RuntimeError, match="Nenhum aviso"):
        NotificadorWhatsApp(repo, enviar=tudo_falha).avisar(PEND)


def test_ciclo_sem_destinatario_nao_marca_como_avisada():
    repo = RepoMemoria()
    i = msg(repo)
    executar_ciclo(CFG, repo, CanaisFalso(), CerebroFalso(), NotificadorWhatsApp(repo, enviar=lambda *a: None))
    assert repo.obter_mensagem(i)["notificada_em"] is None


# ================================================================= criar usuario

def test_criar_usuario_guarda_so_o_hash_e_normaliza_telefone():
    repo = RepoMemoria()
    r = criar_usuario(repo, " Maria ", "Maria Silva", "senha-boa-123", "(11) 91234-5678")
    u = repo.obter_usuario("maria")
    assert r["telefone"] == "5511912345678" and u["avisar"] is True
    assert "senha-boa-123" not in str(u) and u["senha_hash"].startswith("pbkdf2_sha256$")
    assert autenticar(repo, "maria", "senha-boa-123", LimiteTentativas())


def test_criar_usuario_sem_telefone_fica_sem_aviso_e_valida_entradas():
    repo = RepoMemoria()
    criar_usuario(repo, "joao", "João", "senha-boa-123", None)
    assert repo.obter_usuario("joao")["avisar"] is False and repo.obter_usuario("joao")["telefone"] is None
    with pytest.raises(ValueError, match="Telefone"):
        criar_usuario(repo, "x", "X", "senha-boa-123", "123")
    with pytest.raises(SenhaFraca):
        criar_usuario(repo, "x", "X", "curta", None)
    with pytest.raises(ValueError):
        criar_usuario(repo, "", "X", "senha-boa-123", None)


# ================================================================= tela (Streamlit em modo de teste)

def _app():
    import sys as _s
    from atendimento.painel_ui import renderizar
    renderizar(_s.modules["_repo_do_teste"].repo, _s.modules["_repo_do_teste"].config)


@pytest.fixture
def app(monkeypatch):
    from streamlit.testing.v1 import AppTest

    repo = repo_com_usuario()
    msg(repo)
    repo.atualizar_mensagem(1, texto_cliente="TEXTO-PRIVADO-DO-CLIENTE")
    monkeypatch.setitem(sys.modules, "_repo_do_teste", types.SimpleNamespace(repo=repo, config=CFG))
    at = AppTest.from_function(_app, default_timeout=30)
    at.repo = repo
    return at.run()


def _textos(at):
    return " ".join(str(e.value) for e in list(at.info) + list(at.markdown) + list(at.text_area))


def test_tela_sem_login_mostra_so_o_formulario_e_nenhum_dado(app):
    assert [b.label for b in app.button] == ["Entrar"]
    assert "TEXTO-PRIVADO-DO-CLIENTE" not in _textos(app) and not app.text_area


def test_tela_senha_errada_nao_entra(app):
    app.text_input[0].set_value("maria")
    app.text_input[1].set_value("errada")
    app.button[0].click()
    app.run()
    assert [e.value for e in app.error] == ["Usuário ou senha incorretos."]
    assert "TEXTO-PRIVADO-DO-CLIENTE" not in _textos(app)


def test_tela_login_correto_mostra_a_fila_e_aprovar_grava_no_banco(app):
    app.text_input[0].set_value("maria")
    app.text_input[1].set_value("senha-boa-123")
    app.button[0].click()
    app.run()
    assert "TEXTO-PRIVADO-DO-CLIENTE" in _textos(app)
    assert app.text_area[0].value == "Temos do 34 ao 40."
    assert next(b for b in app.button if b.label == "Aprovar e enviar")  # sem editar: so aprova
    assert any("Sem alterações" in e.value for e in app.info)
    app.text_area[0].set_value("Temos do 34 ao 40, pode escolher.")
    app.run()
    assert any("SUA versão" in e.value for e in app.success)  # avisa, antes de enviar, que vai aprender
    next(b for b in app.button if b.label == "Enviar minha resposta e ensinar o agente").click()
    app.run()
    m = app.repo.obter_mensagem(1)
    assert m["status"] == "aprovada" and m["editada"] and m["contexto"]["agente"]["aprovado_por"] == "maria"
    assert any("Aprovada" in s.value for s in app.success)


def test_falha_de_aviso_vira_uma_linha_no_log_e_nao_repete_a_cada_ciclo(caplog):
    import logging
    from atendimento import ciclo

    ciclo._ultimo_log_aviso.clear()
    repo = RepoMemoria()
    msg(repo)
    repo.salvar_usuario("ana", "Ana", "h", "5541988952195", True)

    class SemChave(NotificadorWhatsApp):
        def __init__(self, repo):
            super().__init__(repo, enviar=lambda tel, txt: (_ for _ in ()).throw(KeyError("CALLMEBOT_APIKEY_5541988952195")))

    caplog.set_level(logging.INFO)
    for _ in range(3):
        executar_ciclo(CFG, repo, CanaisFalso(), CerebroFalso(), SemChave(repo))
    avisos = [r for r in caplog.records if "avisar a equipe" in r.getMessage()]
    assert len(avisos) == 1 and avisos[0].exc_info is None
    assert "CALLMEBOT_APIKEY_5541988952195" in avisos[0].getMessage() and "ativar" in avisos[0].getMessage()


def test_ensinar_grava_exemplo_editado_e_valida():
    import pytest
    from atendimento import painel_servico as s

    repo = RepoMemoria()
    u = {"usuario": "ana", "nome": "Ana"}
    s.ensinar(repo, u, "ml", "pre_venda_material", "O coturno é de couro?", "Olá! Sim, o material do exterior é couro legítimo.")
    (e,) = repo.exemplos
    assert (e["origem"], e["canal"], e["categoria"]) == ("editado", "ml", "pre_venda_material")
    with pytest.raises(s.AcessoNegado):
        s.ensinar(repo, None, "ml", "pre_venda_material", "p", "r")
    for pergunta, resposta, categoria in [("", "r", "pre_venda_material"), ("p", "fala no 48999665790", "pre_venda_material"),
                                          ("p", "me chama no whatsapp", "pre_venda_material"), ("p", "r", "outro"),
                                          ("p", "x" * 700, "pre_venda_material")]:
        with pytest.raises(s.ErroAcao):
            s.ensinar(repo, u, "shopee", categoria, pergunta, resposta)
    assert len(repo.exemplos) == 1


def _repo_com_admin():
    from atendimento.auth import hash_senha

    repo = RepoMemoria()
    repo.salvar_usuario("junior", "Junior", hash_senha("senha-forte-123"), None, False, admin=True, acesso_monitor=True)
    repo.salvar_usuario("ana", "Ana", hash_senha("outra-senha-123"), None, False)
    return repo


def test_gerenciar_usuarios_exige_admin_conferido_no_banco():
    import pytest
    from atendimento import painel_servico as s

    repo = _repo_com_admin()
    with pytest.raises(s.AcessoNegado):
        s.listar_usuarios(repo, {"usuario": "ana", "admin": True})  # sessao diz admin, o banco nao
    with pytest.raises(s.AcessoNegado):
        s.salvar_usuario(repo, None, "x1x", "X", "senha-boa-123", None, True, False, False)
    lista = s.listar_usuarios(repo, {"usuario": "junior"})
    assert [u["usuario"] for u in lista] == ["ana", "junior"] and all("senha_hash" not in u for u in lista)


def test_admin_cria_edita_troca_senha_e_nao_se_tranca_para_fora():
    import pytest
    from atendimento import painel_servico as s
    from atendimento.auth import autenticar, LimiteTentativas

    repo, eu = _repo_com_admin(), {"usuario": "junior"}
    assert s.salvar_usuario(repo, eu, "Maria", "Maria", "senha-boa-123", "(41) 98895-2195", True, False, False) == "Usuario criado."
    m = repo.obter_usuario("maria")
    assert (m["acesso_monitor"], m["admin"], m["telefone"], m["avisar"]) == (False, False, "5541988952195", True)
    assert autenticar(repo, "maria", "senha-boa-123", LimiteTentativas())
    # editar sem senha mantem a senha; liga o monitor
    assert s.salvar_usuario(repo, eu, "maria", "Maria S", "", "", True, True, False) == "Usuario atualizado."
    assert repo.obter_usuario("maria")["acesso_monitor"] and autenticar(repo, "maria", "senha-boa-123", LimiteTentativas())
    # trocar senha
    s.salvar_usuario(repo, eu, "maria", "Maria S", "nova-senha-123", "", True, True, False)
    assert autenticar(repo, "maria", "nova-senha-123", LimiteTentativas()) and not autenticar(repo, "maria", "senha-boa-123", LimiteTentativas())
    # desativar
    s.salvar_usuario(repo, eu, "maria", "Maria S", "", "", True, True, False, ativo=False)
    assert not autenticar(repo, "maria", "nova-senha-123", LimiteTentativas())
    for args in [("junior", "J", "", "", True, True, False), ("junior", "J", "", "", True, True, True, False)]:
        with pytest.raises(s.ErroAcao, match="proprio acesso"):
            s.salvar_usuario(repo, eu, *args)


def test_admin_valida_login_senha_telefone_e_novo_sem_senha():
    import pytest
    from atendimento import painel_servico as s

    repo, eu = _repo_com_admin(), {"usuario": "junior"}
    for args in [("A B", "N", "senha-boa-123", None), ("ab", "N", "senha-boa-123", None), ("novo", "", "senha-boa-123", None),
                 ("novo", "N", "", None), ("novo", "N", "curta", None), ("novo", "N", "senha-boa-123", "123")]:
        with pytest.raises(s.ErroAcao):
            s.salvar_usuario(repo, eu, args[0], args[1], args[2], args[3], True, False, False)
    assert repo.obter_usuario("novo") is None


def test_acessos_padrao_sem_coluna_e_regras():
    from atendimento.auth import e_admin, pode_atendimento, pode_monitor

    assert pode_atendimento({"usuario": "x"}) and not pode_atendimento({"acesso_atendimento": False})
    assert not pode_monitor({"usuario": "x"}) and pode_monitor({"usuario": "x", "acesso_monitor": True})
    assert pode_monitor({"usuario": "x"}, frozenset({"x"})) and not e_admin({"usuario": "x"}) and e_admin({"admin": True})


def test_erro_de_bloqueio_do_ml_e_explicado_e_manda_descartar():
    from atendimento.painel_servico import explicar_erro_envio

    texto, descartar = explicar_erro_envio('MLApiError: POST /messages/packs/1/sellers/2 falhou: 403 {"code":"forbidden","message":"blocked_by_claim"}')
    assert descartar and "reclamação" in texto and "Descartar" in texto and "403" not in texto
    assert explicar_erro_envio("403 blocked_by_algo_novo")[1] is True
    texto, descartar = explicar_erro_envio("timeout")
    assert not descartar and "reenviar" in texto


def test_ensinar_sobre_produto_guarda_nota_apaga_o_rascunho_e_a_nota_chega_ao_claude():
    import pytest
    from atendimento import painel_servico as s
    from atendimento.cerebro import montar_mensagem

    repo = RepoMemoria()
    m = msg(repo)  # helper do arquivo: mensagem pendente
    repo.atualizar_mensagem(m["id"] if isinstance(m, dict) else m, contexto={"item_id": "MLB1"})
    id_ = m["id"] if isinstance(m, dict) else m
    u = {"usuario": "ana"}
    with pytest.raises(s.ErroAcao):
        s.ensinar_sobre_produto(repo, u, id_, "  ")
    with pytest.raises(s.ErroAcao):
        s.ensinar_sobre_produto(repo, u, id_, "fale no 48999665790 ou http://x.com")
    with pytest.raises(s.AcessoNegado):
        s.ensinar_sobre_produto(repo, None, id_, "couro")
    s.ensinar_sobre_produto(repo, u, id_, "Material do exterior: couro legítimo")
    assert repo.obter_mensagem(id_) is None
    assert [n["nota"] for n in repo.listar_notas_produto("MLB1")] == ["Material do exterior: couro legítimo"]
    assert "<notas_da_equipe_sobre_o_produto>\n- Material do exterior: couro legítimo" in montar_mensagem(
        "ml_pergunta", {"item_id": "MLB1"}, "é couro?", None, ["Material do exterior: couro legítimo"])


def test_ensinar_sobre_produto_sem_anuncio_na_mensagem_e_recusado():
    import pytest
    from atendimento import painel_servico as s

    repo = RepoMemoria()
    m = msg(repo)
    id_ = m["id"] if isinstance(m, dict) else m
    with pytest.raises(s.ErroAcao, match="anuncio"):
        s.ensinar_sobre_produto(repo, {"usuario": "ana"}, id_, "couro")


# ================================================================= o que o agente aprende com a resposta na tela

def test_situacao_do_aprendizado_cobre_cada_caso():
    from atendimento.painel_servico import situacao_do_aprendizado as s

    m = {"rascunho": "Temos do 34 ao 40.", "categoria_sugerida": "pre_venda_numeracao"}
    assert s(m, "Temos do 34 ao 40.", "pre_venda_numeracao")[0] == "aprovada"
    assert s(m, "  Temos do 34 ao 40.  ", "pre_venda_numeracao")[0] == "aprovada"
    assert s(m, "Tem do 34 ao 38.", "pre_venda_numeracao")[0] == "editada"
    assert s(m, "Temos do 34 ao 40.", "pre_venda_outros")[0] == "categoria_trocada"
    assert s(m, "", "pre_venda_numeracao")[0] == "sem_texto"
    nivel, aviso = s(m, "Tem do 34 ao 38.", "outro")  # texto editado, mas 'outro' nao gera exemplo
    assert nivel == "sem_categoria" and "NÃO ensina" in aviso


def test_o_aviso_da_tela_bate_com_o_que_realmente_vira_exemplo():
    """Consistencia: o que o aviso promete e o que o ciclo grava depois do envio."""
    from atendimento.ciclo import registrar_exemplo
    from atendimento.painel_servico import aprovar, situacao_do_aprendizado

    for texto, cat, vira_exemplo in (("Versão da Maria.", "pre_venda_numeracao", True), ("Versão da Maria.", "outro", False)):
        repo = repo_com_usuario()
        i = msg(repo)
        nivel, _ = situacao_do_aprendizado(repo.obter_mensagem(i), texto, cat)
        aprovar(repo, USER, i, texto, cat)
        registrar_exemplo(repo, repo.obter_mensagem(i))
        assert (repo.contar_exemplos() > 0) == vira_exemplo == (nivel != "sem_categoria")


def test_botao_apagar_e_escrever_a_minha_limpa_o_campo_e_pede_resposta(app):
    app.text_input[0].set_value("maria")
    app.text_input[1].set_value("senha-boa-123")
    app.button[0].click()
    app.run()
    next(b for b in app.button if b.label == "Apagar e escrever a minha").click()
    app.run()
    assert app.text_area[0].value == ""
    assert any("Escreva a resposta" in e.value for e in app.warning)
    app.text_area[0].set_value("Minha resposta do zero.")
    app.run()
    assert any("SUA versão" in e.value for e in app.success)


def test_aba_usuarios_cria_com_exigir_troca_e_senha_nova_do_admin_remarca_ou_limpa():
    repo = repo_com_usuario()
    repo.atualizar_usuario("maria", admin=True)
    admin = repo.obter_usuario("maria")
    salvar_usuario = __import__("atendimento.painel_servico", fromlist=["x"]).salvar_usuario
    salvar_usuario(repo, admin, "carlos", "Carlos", "provisoria-123", None, True, False, False, exigir_troca=True)
    assert repo.obter_usuario("carlos")["trocar_senha"] is True
    salvar_usuario(repo, admin, "carlos", "Carlos", "outra-senha-123", None, True, False, False, exigir_troca=False)
    assert repo.obter_usuario("carlos")["trocar_senha"] is False
    salvar_usuario(repo, admin, "ana", "Ana", "senha-da-ana-123", None, True, False, False)  # sem pedir: nao grava o campo
    assert "trocar_senha" not in repo.obter_usuario("ana")


def test_tela_mostra_faixa_da_fila_indicadores_de_pizza_e_a_aba_do_agente_sozinho(app):
    app.text_input[0].set_value("maria")
    app.text_input[1].set_value("senha-boa-123")
    app.button[0].click()
    app.run()
    assert any("esperando a sua resposta" in e.value for e in app.markdown)  # faixa de destaque no topo
    assert [e.label for e in app.expander if "indo" in e.label] == ["📊 Como o agente está indo"]
    assert any(e.type in ("arrow_vega_lite_chart", "vega_lite_chart") for e in app.main)  # pizza de pendencias
    opcoes = [o for r in app.radio for o in r.options]
    assert opcoes[:5] == ["Responder", "Agente sozinho", "Ensinar", "Autonomia", "Histórico"]
    app.radio[0].set_value("Agente sozinho").run()
    assert any("Nenhuma resposta automática" in e.value for e in app.info)


def test_cartao_mostra_foto_produto_e_rastreio_e_explica_o_motivo_em_portugues(app):
    app.session_state["usuario_painel"] = {"usuario": "maria", "nome": "Maria"}
    m = app.repo.listar_mensagens("pendente")[0]
    app.repo.atualizar_mensagem(m["id"], contexto={
        "foto": "https://exemplo.com/f.jpg", "produto": "Bota Dakota D2441", "link": "https://exemplo.com/p",
        "entrega": {"ultima_atualizacao": "Pedido em transito", "em": "10/12/2026", "previsao": "15/12/2026"},
        "agente": {"motivos": ["categoria ainda em modo revisar", "o agente deixou nota interna", "confianca 0.60 abaixo de 0.80"]}})
    app.run()
    texto = " ".join(e.value for e in list(app.markdown) + list(app.info) + list(app.caption))
    assert "Bota Dakota D2441" in texto and "Rastreio do pedido" in texto and "previsão de entrega 15/12/2026" in texto
    assert "ainda não foi liberado para responder sozinho" in texto and "pediu para uma pessoa conferir" in texto
    assert "image" in {e.type for e in app.main} and "link_button" in {e.type for e in app.main}


def test_administrador_libera_assunto_para_responder_sozinho_e_outros_nao(app):
    from atendimento.painel_servico import AcessoNegado, liberar_automatico

    with pytest.raises(AcessoNegado):
        liberar_automatico(app.repo, {"usuario": "maria"}, "entrega_prazo")
    liberar_automatico(app.repo, {"usuario": "junior", "admin": True}, "entrega_prazo")
    assert app.repo.obter_modos()["entrega_prazo"] == "auto"
    with pytest.raises(ValueError):
        liberar_automatico(app.repo, {"usuario": "junior", "admin": True}, "outro")


def test_erro_de_mensagem_censurada_pela_shopee_vira_orientacao_para_reescrever():
    from atendimento.painel_servico import explicar_erro_envio

    texto, descartar = explicar_erro_envio('ShopeeApiError: 491 {"error":"message_is_censored","message":"Message is censored due to blacklist keywords."}')
    assert "palavra" in texto and "aprove de novo" in texto and descartar is False


def test_palavras_suspeitas_sao_as_que_nunca_apareceram_em_respostas_enviadas():
    from atendimento.painel_servico import palavras_nunca_aceitas

    repo = RepoMemoria()
    for i, texto in enumerate(["Olá, tudo bem? Agradecemos pelo interesse em nosso produto!", "Seu pedido está em preparação para envio."]):
        repo.inserir_mensagem({"canal": "shopee", "conta": "s", "ref_externa": str(i), "ultima_msg_id": str(i), "texto_cliente": "x",
                               "status": "enviada", "resposta_final": texto})
    usuario = {"usuario": "maria"}
    assert palavras_nunca_aceitas(repo, usuario, "Agradecemos o interesse. Vamos registrar a necessidade do pedido", "shopee") == \
        ["vamos", "registrar", "necessidade"]
    assert palavras_nunca_aceitas(repo, usuario, "qualquer texto novo", "ml_pergunta") == []  # sem historico no canal: nao chuta


# ---------------------------------------------------------------- assuntos criados pela equipe

def test_cancelamento_e_assunto_fixo_e_a_equipe_cria_novos():
    from atendimento.modelos import CATEGORIAS

    assert "cancelamento_reembolso" in CATEGORIAS
    repo = RepoMemoria()
    u = {"usuario": "ana", "nome": "Ana"}
    codigo = srv.criar_categoria(repo, u, "  Troca de   Endereço! ")
    assert codigo == "troca_de_endereco"
    assert repo.categorias()[-2:] == ("sem_conteudo", "outro") and "troca_de_endereco" in repo.categorias()
    assert repo.listar_categorias_extras()[0]["rotulo"] == "Troca de Endereço!"
    with pytest.raises(srv.ErroAcao):
        srv.criar_categoria(repo, u, "Troca de endereço")  # ja existe
    with pytest.raises(srv.ErroAcao):
        srv.criar_categoria(repo, u, "Outro")  # nome que bate com assunto fixo
    with pytest.raises(srv.ErroAcao):
        srv.criar_categoria(repo, u, "ab")
    with pytest.raises(srv.AcessoNegado):
        srv.criar_categoria(repo, None, "Qualquer coisa")


def test_assunto_novo_vale_para_aprovar_ensinar_modo_e_treino():
    repo = RepoMemoria()
    u = {"usuario": "ana", "nome": "Ana", "admin": True}
    codigo = srv.criar_categoria(repo, u, "Nota fiscal")
    repo.inserir_mensagem({"canal": "shopee", "conta": "shopee_1", "ultima_msg_id": "1", "texto_cliente": "Preciso da NF", "rascunho": "Oi", "categoria": "outro"})
    mid = next(iter(repo.mensagens))
    srv.aprovar(repo, u, mid, "Enviamos a nota fiscal junto do pedido.", codigo)
    assert repo.mensagens[mid]["categoria"] == codigo and repo.mensagens[mid]["editada"] is True
    srv.ensinar(repo, u, "shopee", codigo, "Quero a nota fiscal", "Ela vai junto com o pedido.")
    assert repo.obter_modos()[codigo] == "revisar"
    assert codigo in {l["categoria"] for l in srv.resumo_treino(repo, u, types.SimpleNamespace(min_revisoes=20, taxa_aprovacao=0.9))}
    srv.liberar_automatico(repo, u, codigo)
    assert repo.obter_modos()[codigo] == "auto"


def test_cerebro_envia_o_assunto_novo_ao_modelo_e_aceita_a_resposta():
    from atendimento.cerebro import interpretar, montar_categorias_da_equipe, schema_saida

    repo = RepoMemoria()
    srv.criar_categoria(repo, {"usuario": "ana"}, "Nota fiscal")
    assert "nota_fiscal: Nota fiscal" in montar_categorias_da_equipe(repo)
    assert "nota_fiscal" in schema_saida(repo.categorias())["properties"]["categoria"]["enum"]
    assert "sem_conteudo" not in schema_saida(repo.categorias())["properties"]["categoria"]["enum"]
    bruto = '{"categoria":"nota_fiscal","resposta":"A nota vai junto.","confianca":0.9,"nota_interna":""}'
    assert interpretar(bruto, "shopee", repo.categorias()).categoria == "nota_fiscal"
    assert interpretar(bruto, "shopee").categoria == "outro"  # sem a lista nova, continua sendo desconhecida


def test_tela_cria_assunto_novo_ja_escolhe_e_aprova_com_ele(app):
    app.text_input[0].set_value("maria")
    app.text_input[1].set_value("senha-boa-123")
    app.button[0].click()
    app.run()
    assert any("Criar um assunto novo" in e.label for e in app.expander)
    campo = next(t for t in app.text_input if "Nome do assunto" in t.label)
    campo.set_value("Cancelamento de pedido")
    app.run()
    next(b for b in app.button if b.label == "Criar e escolher este assunto").click()
    app.run()
    assert [e["rotulo"] for e in app.repo.listar_categorias_extras()] == ["Cancelamento de pedido"]
    seletor = next(s for s in app.selectbox if "Assunto da mensagem" in s.label)
    assert seletor.value == "cancelamento_de_pedido"  # ja ficou escolhido
    app.text_area[0].set_value("Quem faz o estorno é a plataforma; acompanhe em Meus Pedidos.")
    app.run()
    next(b for b in app.button if "Enviar minha resposta" in b.label).click()
    app.run()
    m = app.repo.obter_mensagem(1)
    assert m["status"] == "aprovada" and m["categoria"] == "cancelamento_de_pedido"


def test_evolucao_do_treino_e_um_numero_so_e_aponta_o_proximo_assunto():
    repo = RepoMemoria()
    cfg = types.SimpleNamespace(min_revisoes=10, taxa_aprovacao=0.9)
    u = {"usuario": "ana"}
    e0 = srv.evolucao_treino(repo, u, cfg)
    assert e0["progresso"] == 0 and e0["autonomos"] == 0 and e0["proximo"] is None and e0["total"] >= 9
    for k in range(5):
        i = msg(repo)
        repo.atualizar_mensagem(i, status="enviada", categoria="entrega_prazo", categoria_sugerida="entrega_prazo", editada=False)
    repo.definir_modo("agradecimento", "auto")
    e = srv.evolucao_treino(repo, u, cfg)
    assert e["autonomos"] == 1 and e["proximo"]["categoria"] == "entrega_prazo" and e["proximo"]["revisoes"] == 5
    assert e["progresso"] == pytest.approx((1 + 0.5) / e["total"])  # agradecimento 100% + entrega 50%


def test_tela_mostra_o_treino_discretamente(app):
    app.text_input[0].set_value("maria")
    app.text_input[1].set_value("senha-boa-123")
    app.button[0].click()
    app.run()
    assert any("Treino do agente" in c.value for c in app.caption)
    assert len(app.get("progress")) >= 1
