from atendimento.acesso_monitor import lista_permitidos, validar_acesso
from atendimento.auth import LimiteTentativas, hash_senha
from atendimento.repositorio import RepoMemoria


def _repo():
    repo = RepoMemoria()
    repo.salvar_usuario("junior", "Junior", hash_senha("senha-forte-123"), None, False)
    repo.salvar_usuario("ana", "Ana", hash_senha("outra-senha-123"), None, False)
    return repo


def test_lista_permitidos_aceita_virgula_espaco_e_maiusculas_e_vazia_nao_libera_ninguem():
    assert lista_permitidos(" Junior, fabio;ana  ") == {"junior", "fabio", "ana"}
    assert lista_permitidos("") == frozenset() and lista_permitidos(None) == frozenset()


def test_so_entra_quem_esta_na_lista_e_com_senha_certa():
    repo, perm = _repo(), lista_permitidos("junior")
    ok, erro = validar_acesso(repo, "Junior", "senha-forte-123", perm, LimiteTentativas())
    assert ok["usuario"] == "junior" and "senha_hash" not in ok and erro is None
    assert validar_acesso(repo, "junior", "errada", perm, LimiteTentativas()) == (None, "Usuário ou senha incorretos.")
    usuario, erro = validar_acesso(repo, "ana", "outra-senha-123", perm, LimiteTentativas())
    assert usuario is None and "não tem acesso" in erro
    assert validar_acesso(repo, "junior", "senha-forte-123", frozenset(), LimiteTentativas())[0] is None


def test_bloqueia_depois_de_varios_erros():
    repo, perm, lim = _repo(), lista_permitidos("junior"), LimiteTentativas()
    for _ in range(5):
        validar_acesso(repo, "junior", "x", perm, lim)
    assert "Muitas tentativas" in validar_acesso(repo, "junior", "senha-forte-123", perm, lim)[1]


def test_acesso_vem_da_marca_monitor_do_usuario_mesmo_sem_lista_nos_secrets():
    repo = _repo()
    repo.atualizar_usuario("ana", acesso_monitor=True)
    ok, erro = validar_acesso(repo, "ana", "outra-senha-123", frozenset(), LimiteTentativas())
    assert ok and erro is None
    repo.atualizar_usuario("ana", acesso_monitor=False)
    assert validar_acesso(repo, "ana", "outra-senha-123", frozenset(), LimiteTentativas())[0] is None
