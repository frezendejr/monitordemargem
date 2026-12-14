"""Login do painel: senha guardada so como hash PBKDF2-SHA256 (com sal), comparacao em tempo constante
e bloqueio temporario depois de varias tentativas erradas."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time

ITERACOES = 600_000
SENHA_MINIMA = 8
MAX_ERROS = 5
JANELA_S = 15 * 60       # erros contados nos ultimos 15 min
BLOQUEIO_S = 15 * 60     # bloqueio depois de MAX_ERROS erros na janela
_PREFIXO = "pbkdf2_sha256"


class SenhaFraca(ValueError):
    pass


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def hash_senha(senha: str, iteracoes: int = ITERACOES, sal: bytes | None = None) -> str:
    if len(senha) < SENHA_MINIMA:
        raise SenhaFraca(f"A senha precisa ter pelo menos {SENHA_MINIMA} caracteres")
    sal = sal if sal is not None else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), sal, iteracoes)
    return f"{_PREFIXO}${iteracoes}${_b64(sal)}${_b64(dk)}"


def verificar_senha(senha: str, hash_guardado: str) -> bool:
    try:
        prefixo, it, sal_b64, dk_b64 = hash_guardado.split("$")
        if prefixo != _PREFIXO:
            return False
        iteracoes = int(it)
        sal, esperado = base64.b64decode(sal_b64), base64.b64decode(dk_b64)
    except (ValueError, AttributeError):
        return False
    calculado = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), sal, iteracoes)
    return hmac.compare_digest(calculado, esperado)


_HASH_FALSO = hash_senha("senha-falsa-para-igualar-o-tempo", iteracoes=ITERACOES)


class LimiteTentativas:
    """Conta erros de login por usuario. Em memoria do processo do painel (basta para frear tentativas
    em sequencia; reiniciar o app zera a contagem)."""

    def __init__(self, relogio=time.monotonic):
        self._relogio = relogio
        self._erros: dict[str, list[float]] = {}

    def _recentes(self, usuario: str) -> list[float]:
        agora = self._relogio()
        validos = [t for t in self._erros.get(usuario, []) if agora - t < JANELA_S]
        self._erros[usuario] = validos
        return validos

    def bloqueado(self, usuario: str) -> bool:
        erros = self._recentes(usuario)
        return len(erros) >= MAX_ERROS and self._relogio() - erros[-1] < BLOQUEIO_S

    def registrar_erro(self, usuario: str) -> None:
        self._recentes(usuario).append(self._relogio())

    def limpar(self, usuario: str) -> None:
        self._erros.pop(usuario, None)


LIMITE_PADRAO = LimiteTentativas()


class LoginBloqueado(Exception):
    pass


def autenticar(repo, usuario: str, senha: str, limite: LimiteTentativas | None = None) -> dict | None:
    """Devolve o usuario (sem o hash) se usuario e senha conferem e a conta esta ativa; senao None.
    Levanta LoginBloqueado depois de varios erros seguidos. Gasta o mesmo tempo quando o usuario
    nao existe, para nao revelar quais usuarios existem."""
    limite = limite or LIMITE_PADRAO
    chave = re.sub(r"\s+", "", usuario or "").lower()
    if not chave or not senha:
        return None
    if limite.bloqueado(chave):
        raise LoginBloqueado("Muitas tentativas erradas. Tente de novo em alguns minutos.")
    registro = repo.obter_usuario(chave)
    valido = verificar_senha(senha, registro["senha_hash"] if registro else _HASH_FALSO)
    if not (registro and valido and registro.get("ativo", True)):
        limite.registrar_erro(chave)
        return None
    limite.limpar(chave)
    return {k: v for k, v in registro.items() if k != "senha_hash"}


def normalizar_usuario(usuario: str) -> str:
    return re.sub(r"\s+", "", usuario or "").lower()


def normalizar_telefone(telefone: str | None) -> str | None:
    """So digitos, com 55 na frente (aceita '(11) 91234-5678'). None se vazio ou invalido."""
    digitos = re.sub(r"\D", "", telefone or "")
    if not digitos:
        return None
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    return digitos if len(digitos) in (12, 13) and digitos.startswith("55") else None


def pode_atendimento(usuario: dict) -> bool:
    return usuario.get("acesso_atendimento") is not False  # sem a coluna (antes da migracao) = pode


def pode_monitor(usuario: dict, permitidos_nos_secrets: frozenset[str] = frozenset()) -> bool:
    return bool(usuario.get("acesso_monitor")) or normalizar_usuario(usuario.get("usuario")) in permitidos_nos_secrets


def e_admin(usuario: dict | None) -> bool:
    return bool(usuario and usuario.get("admin"))


class ErroSenha(ValueError):
    """Motivo (em portugues, para mostrar na tela) de a troca de senha nao ter sido feita."""


def trocar_senha(repo, usuario: str, atual: str, nova: str, confirmacao: str, limite: LimiteTentativas | None = None) -> None:
    """Troca a senha do proprio usuario. Confere a senha atual (com o mesmo freio de tentativas do login).
    Os logins que duram dos outros aparelhos deixam de valer (o token carrega uma impressao da senha)."""
    if not atual:
        raise ErroSenha("Digite a senha atual.")
    if nova != confirmacao:
        raise ErroSenha("A confirmação não é igual à nova senha.")
    if nova == atual:
        raise ErroSenha("A nova senha precisa ser diferente da atual.")
    try:
        novo_hash = hash_senha(nova)
    except SenhaFraca as exc:
        raise ErroSenha(str(exc)) from exc
    try:
        confere = autenticar(repo, usuario, atual, limite)
    except LoginBloqueado as exc:
        raise ErroSenha(str(exc)) from exc
    if not confere:
        raise ErroSenha("A senha atual está incorreta.")
    campos = {"senha_hash": novo_hash}
    if confere.get("trocar_senha"):  # so manda o campo se a coluna existe e esta marcada
        campos["trocar_senha"] = False
    repo.atualizar_usuario(normalizar_usuario(usuario), **campos)


def definir_primeira_senha(repo, usuario: str, nova: str, confirmacao: str) -> None:
    """Primeiro acesso: troca a senha provisoria por uma que so a pessoa conhece e tira a marca 'trocar_senha'.
    A pessoa acabou de entrar com a provisoria, entao ela nao e pedida de novo."""
    registro = repo.obter_usuario(normalizar_usuario(usuario))
    if not registro or not registro.get("trocar_senha"):
        raise ErroSenha("Esta conta não precisa criar uma senha agora.")
    if nova != confirmacao:
        raise ErroSenha("A confirmação não é igual à nova senha.")
    try:
        novo_hash = hash_senha(nova)
    except SenhaFraca as exc:
        raise ErroSenha(str(exc)) from exc
    if verificar_senha(nova, registro["senha_hash"]):
        raise ErroSenha("Escolha uma senha diferente da provisória que você recebeu.")
    repo.atualizar_usuario(normalizar_usuario(usuario), senha_hash=novo_hash, trocar_senha=False)
