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
