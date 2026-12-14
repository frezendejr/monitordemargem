import pytest
from atendimento.auth import hash_senha
from atendimento.repositorio import RepoMemoria
from atendimento.sessao import VALIDADE_DIAS, gerar_token, validar_token

SEGREDO = "segredo-do-servidor"


def _repo():
    repo = RepoMemoria()
    repo.salvar_usuario("junior", "Junior", hash_senha("senha-forte-123"), None, False, acesso_monitor=True)
    return repo


def test_token_valido_devolve_o_usuario_sem_o_hash():
    repo = _repo()
    token = gerar_token(repo.obter_usuario("junior"), SEGREDO)
    u = validar_token(repo, token, SEGREDO)
    assert u["usuario"] == "junior" and u["acesso_monitor"] and "senha_hash" not in u


def test_token_adulterado_de_outro_segredo_vazio_ou_lixo_nao_vale():
    repo = _repo()
    token = gerar_token(repo.obter_usuario("junior"), SEGREDO)
    assert validar_token(repo, token, "outro-segredo") is None
    assert validar_token(repo, token[:-4] + "AAAA", SEGREDO) is None
    for ruim in (None, "", "lixo", "bGl4bw=="):
        assert validar_token(repo, ruim, SEGREDO) is None
    assert validar_token(repo, token, "") is None


def test_token_vence_depois_de_30_dias():
    repo = _repo()
    token = gerar_token(repo.obter_usuario("junior"), SEGREDO, agora=1_000_000)
    assert validar_token(repo, token, SEGREDO, agora=1_000_000 + (VALIDADE_DIAS - 1) * 86400)
    assert validar_token(repo, token, SEGREDO, agora=1_000_000 + (VALIDADE_DIAS + 1) * 86400) is None


def test_token_deixa_de_valer_se_trocar_a_senha_desativar_ou_apagar_o_usuario():
    repo = _repo()
    token = gerar_token(repo.obter_usuario("junior"), SEGREDO)
    repo.atualizar_usuario("junior", ativo=False)
    assert validar_token(repo, token, SEGREDO) is None
    repo.atualizar_usuario("junior", ativo=True)
    assert validar_token(repo, token, SEGREDO)
    repo.salvar_usuario("junior", "Junior", hash_senha("outra-senha-123"), None, False)
    assert validar_token(repo, token, SEGREDO) is None
    assert validar_token(RepoMemoria(), token, SEGREDO) is None


def test_token_de_um_usuario_nao_serve_para_outro():
    repo = _repo()
    repo.salvar_usuario("ana", "Ana", hash_senha("outra-senha-123"), None, False)
    t_ana = gerar_token(repo.obter_usuario("ana"), SEGREDO)
    assert validar_token(repo, t_ana, SEGREDO)["usuario"] == "ana"


# ---------------------------------------------------------------- login unico (token de passagem) e troca de senha

def test_token_de_passagem_nao_vale_como_login_que_dura_e_vice_versa():
    repo = _repo()
    registro = repo.obter_usuario("junior")
    passagem = gerar_token(registro, SEGREDO, segundos=300, finalidade="sso1")
    assert validar_token(repo, passagem, SEGREDO, finalidade="sso1")["usuario"] == "junior"
    assert validar_token(repo, passagem, SEGREDO) is None                      # nao e um login que dura
    assert validar_token(repo, passagem, SEGREDO, finalidade="sso0") is None   # nem muda de 'lembrar' no caminho
    duradouro = gerar_token(registro, SEGREDO)
    assert validar_token(repo, duradouro, SEGREDO, finalidade="sso1") is None


def test_token_de_passagem_vence_em_5_minutos():
    repo = _repo()
    t = gerar_token(repo.obter_usuario("junior"), SEGREDO, agora=1_000_000, segundos=300, finalidade="sso0")
    assert validar_token(repo, t, SEGREDO, agora=1_000_000 + 299, finalidade="sso0")
    assert validar_token(repo, t, SEGREDO, agora=1_000_000 + 301, finalidade="sso0") is None


def test_trocar_senha_exige_a_atual_confere_a_confirmacao_e_o_minimo():
    from atendimento.auth import ErroSenha, LimiteTentativas, autenticar, trocar_senha

    repo, limite = _repo(), LimiteTentativas()
    for args, trecho in ((("", "nova-senha-123", "nova-senha-123"), "senha atual"),
                         (("senha-forte-123", "nova-senha-123", "outra-coisa-123"), "confirmação"),
                         (("senha-forte-123", "senha-forte-123", "senha-forte-123"), "diferente"),
                         (("senha-forte-123", "curta", "curta"), "pelo menos 8"),
                         (("errada-errada-1", "nova-senha-123", "nova-senha-123"), "incorreta")):
        with pytest.raises(ErroSenha, match=trecho):
            trocar_senha(repo, "junior", *args, limite=limite)
    assert autenticar(repo, "junior", "senha-forte-123", limite)  # nada mudou nas tentativas que falharam
    trocar_senha(repo, "junior", "senha-forte-123", "nova-senha-123", "nova-senha-123", limite=limite)
    assert autenticar(repo, "junior", "nova-senha-123", limite)
    assert autenticar(repo, "junior", "senha-forte-123", limite) is None


def test_trocar_senha_invalida_o_login_que_dura_dos_outros_aparelhos():
    from atendimento.auth import trocar_senha

    repo = _repo()
    token = gerar_token(repo.obter_usuario("junior"), SEGREDO)
    trocar_senha(repo, "junior", "senha-forte-123", "nova-senha-123", "nova-senha-123")
    assert validar_token(repo, token, SEGREDO) is None
    assert validar_token(repo, gerar_token(repo.obter_usuario("junior"), SEGREDO), SEGREDO)


def test_trocar_senha_tem_o_mesmo_freio_do_login():
    from atendimento.auth import ErroSenha, LimiteTentativas, trocar_senha

    repo, limite = _repo(), LimiteTentativas()
    for _ in range(5):
        with pytest.raises(ErroSenha):
            trocar_senha(repo, "junior", "errada-errada-1", "nova-senha-123", "nova-senha-123", limite=limite)
    with pytest.raises(ErroSenha, match="Muitas tentativas"):
        trocar_senha(repo, "junior", "senha-forte-123", "nova-senha-123", "nova-senha-123", limite=limite)


# ---------------------------------------------------------------- primeiro acesso (senha provisoria)

def _repo_com_provisoria(senha="prov-isoria-1"):
    repo = RepoMemoria()
    repo.salvar_usuario("carlos", "Carlos", hash_senha(senha), None, False, trocar_senha=True)
    return repo


def test_definir_primeira_senha_tira_a_marca_e_a_provisoria_deixa_de_funcionar():
    from atendimento.auth import autenticar, definir_primeira_senha

    repo = _repo_com_provisoria()
    assert autenticar(repo, "carlos", "prov-isoria-1")["trocar_senha"] is True
    definir_primeira_senha(repo, "carlos", "minha-senha-nova", "minha-senha-nova")
    assert autenticar(repo, "carlos", "prov-isoria-1") is None
    assert autenticar(repo, "carlos", "minha-senha-nova")["trocar_senha"] is False


def test_definir_primeira_senha_recusa_igual_a_provisoria_curta_confirmacao_errada_e_conta_normal():
    from atendimento.auth import ErroSenha, definir_primeira_senha

    repo = _repo_com_provisoria()
    for nova, conf, trecho in (("prov-isoria-1", "prov-isoria-1", "diferente"), ("curta", "curta", "pelo menos 8"),
                               ("minha-senha-nova", "outra-coisa-12", "confirmação")):
        with pytest.raises(ErroSenha, match=trecho):
            definir_primeira_senha(repo, "carlos", nova, conf)
    assert repo.obter_usuario("carlos")["trocar_senha"] is True
    repo.atualizar_usuario("carlos", trocar_senha=False)
    with pytest.raises(ErroSenha, match="não precisa"):
        definir_primeira_senha(repo, "carlos", "minha-senha-nova", "minha-senha-nova")


def test_gerar_acessos_cria_com_marca_nao_mexe_em_quem_existe_e_redefine_so_com_flag():
    from atendimento.auth import autenticar
    from gerar_acessos_iniciais import login_do_nome, preparar, texto_para_enviar

    repo = _repo()  # 'junior' ja existe
    acessos, avisos = preparar(repo, ["Carlos", "João Silva", "Junior", "Zé"], {"carlos"}, None, False, gerar=iter(["aaaa-bbbb-cccc", "dddd-eeee-ffff"]).__next__)
    assert [a["login"] for a in acessos] == ["carlos", "joao"] and len(avisos) == 2  # Junior existe, 'Zé' vira 'ze' (curto)
    assert repo.obter_usuario("carlos")["trocar_senha"] and repo.obter_usuario("carlos")["acesso_monitor"]
    assert not repo.obter_usuario("joao")["acesso_monitor"] and not repo.obter_usuario("joao")["admin"]
    assert autenticar(repo, "carlos", "aaaa-bbbb-cccc") and autenticar(repo, "junior", "senha-forte-123")  # junior intacto
    acessos, _ = preparar(repo, ["Junior"], set(), "provisoria-123", True)
    assert repo.obter_usuario("junior")["trocar_senha"] and autenticar(repo, "junior", "provisoria-123")
    assert login_do_nome("João Silva") == "joao" and "carlos" in texto_para_enviar("Carlos", "carlos", "x")


def test_senha_provisoria_gerada_e_facil_de_digitar_e_diferente_a_cada_vez():
    from gerar_acessos_iniciais import gerar_senha_provisoria

    senhas = {gerar_senha_provisoria() for _ in range(50)}
    assert len(senhas) == 50
    assert all(len(s) == 14 and set(s) <= set("abcdefghjkmnpqrstuvwxyz23456789-") for s in senhas)


def test_tela_obrigatoria_de_primeiro_acesso_bloqueia_ate_criar_a_senha(tmp_path):
    from streamlit.testing.v1 import AppTest
    import sys, types

    repo = _repo_com_provisoria()
    sys.modules["_repo_primeiro"] = types.SimpleNamespace(repo=repo)

    def app():
        import sys as _s
        import streamlit as st
        from atendimento import minha_conta
        repo = _s.modules["_repo_primeiro"].repo
        st.session_state.setdefault("u", repo.obter_usuario("carlos"))
        minha_conta.exigir_primeiro_acesso(st, repo, st.session_state["u"], "x", "u")
        st.write("CONTEUDO LIBERADO")

    at = AppTest.from_function(app, default_timeout=30).run()
    assert not at.markdown or all("CONTEUDO LIBERADO" not in m.value for m in at.markdown)
    at.text_input[0].set_value("minha-senha-nova")
    at.text_input[1].set_value("minha-senha-nova")
    at.button[0].click().run()
    assert any("CONTEUDO LIBERADO" in m.value for m in at.markdown)
    assert repo.obter_usuario("carlos")["trocar_senha"] is False


def test_arquivo_de_acessos_traz_mensagem_unica_do_grupo_e_as_individuais(tmp_path):
    from gerar_acessos_iniciais import escrever_arquivo, texto_para_o_grupo

    acessos = [{"nome": "Carlos", "login": "carlos", "senha": "aaaa-bbbb-cccc", "novo": True, "monitor": False},
               {"nome": "Ana Lima", "login": "ana", "senha": "dddd-eeee-ffff", "novo": False, "monitor": True}]
    grupo = texto_para_o_grupo(acessos)
    assert "carlos" in grupo and "aaaa-bbbb-cccc" in grupo and "dddd-eeee-ffff" in grupo and "Ana →" in grupo
    arq = tmp_path / "a.txt"
    escrever_arquivo(str(arq), acessos)
    conteudo = arq.read_text(encoding="utf-8")
    assert "MENSAGEM UNICA PARA O GRUPO" in conteudo and conteudo.count("Senha provisória:") == 2
    escrever_arquivo(str(arq), acessos[:1])
    assert "MENSAGEM UNICA PARA O GRUPO" not in arq.read_text(encoding="utf-8")  # uma pessoa so: sem bloco de grupo
