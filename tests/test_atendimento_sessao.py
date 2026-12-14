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
