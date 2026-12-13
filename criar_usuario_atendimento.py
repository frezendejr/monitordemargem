"""Cria ou atualiza um funcionario do painel de atendimento. Rode no SEU computador (ou na VM):

    python criar_usuario_atendimento.py maria "Maria Silva" --telefone "(11) 91234-5678"
    python criar_usuario_atendimento.py maria "Maria Silva"             # trocar a senha dela
    python criar_usuario_atendimento.py maria --desativar               # bloqueia o acesso
    python criar_usuario_atendimento.py --listar
    python criar_usuario_atendimento.py junior "Junior" --admin --monitor   # primeiro administrador
(depois do primeiro administrador, o resto se cadastra na aba Usuarios do painel)

A senha e pedida no terminal (nao aparece na tela) e guardada so como hash. Precisa do .env com
SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY. O telefone e o WhatsApp que recebe o aviso de
"mensagens aguardando aprovacao" (deixe em branco para nao avisar).
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from dotenv import load_dotenv

from atendimento.auth import SENHA_MINIMA, SenhaFraca, hash_senha, normalizar_telefone, normalizar_usuario
from atendimento.repositorio import RepoSupabase


def criar_usuario(repo, usuario: str, nome: str, senha: str, telefone: str | None, avisar: bool = True, **acessos) -> dict:
    usuario = normalizar_usuario(usuario)
    if not usuario:
        raise ValueError("Informe o nome de usuario")
    if not nome.strip():
        raise ValueError("Informe o nome da pessoa")
    tel = None
    if telefone and telefone.strip():
        tel = normalizar_telefone(telefone)
        if tel is None:
            raise ValueError("Telefone invalido (use DDD + numero, ex.: (11) 91234-5678)")
    repo.salvar_usuario(usuario, nome.strip(), hash_senha(senha), tel, avisar and tel is not None, **acessos)
    return {"usuario": usuario, "nome": nome.strip(), "telefone": tel}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("usuario", nargs="?")
    ap.add_argument("nome", nargs="?", default="")
    ap.add_argument("--telefone")
    ap.add_argument("--sem-aviso", action="store_true", help="nao enviar aviso de WhatsApp para esta pessoa")
    ap.add_argument("--senha-visivel", action="store_true", help="digitar a senha com ela aparecendo na tela (limpa depois)")
    ap.add_argument("--admin", action="store_true", default=None, help="pode gerenciar usuarios na aba Usuarios do painel")
    ap.add_argument("--monitor", action="store_true", default=None, help="pode entrar no monitor de margem")
    ap.add_argument("--desativar", action="store_true")
    ap.add_argument("--listar", action="store_true")
    args = ap.parse_args(argv)

    load_dotenv()
    repo = RepoSupabase()
    if args.listar:
        for u in repo.listar_usuarios(so_ativos=False):
            print(f"{u['usuario']:<16} {u['nome']:<24} tel={u.get('telefone') or '-':<14} "
                  f"aviso={'sim' if u.get('avisar') else 'nao'} ativo={'sim' if u.get('ativo') else 'nao'}")
        return 0
    if not args.usuario:
        ap.print_help()
        return 1
    if args.desativar:
        try:
            repo.desativar_usuario(normalizar_usuario(args.usuario))
        except KeyError:
            print(f"Usuario '{args.usuario}' nao existe (use --listar para ver os cadastrados).")
            return 1
        print(f"Usuario {args.usuario} desativado.")
        return 0
    if not args.nome:
        print("Informe o nome da pessoa (segundo argumento).")
        return 1
    if args.senha_visivel:  # para terminais onde o campo escondido nao funciona
        senha = input(f"Senha para {args.usuario} (minimo {SENHA_MINIMA} caracteres; aparece na tela): ")
        os.system("cls" if os.name == "nt" else "clear")  # apaga a senha da tela
    else:
        senha = getpass.getpass(f"Senha para {args.usuario} (minimo {SENHA_MINIMA} caracteres): ")
        if senha != getpass.getpass("Repita a senha: "):
            print("As senhas nao conferem.")
            return 1
    try:
        r = criar_usuario(repo, args.usuario, args.nome, senha, args.telefone, avisar=not args.sem_aviso,
                          admin=args.admin, acesso_monitor=args.monitor)
    except (ValueError, SenhaFraca) as exc:
        print(f"Nao foi possivel criar: {exc}")
        return 1
    print(f"Usuario '{r['usuario']}' salvo. Aviso por WhatsApp: {r['telefone'] or 'desligado (sem telefone)'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
