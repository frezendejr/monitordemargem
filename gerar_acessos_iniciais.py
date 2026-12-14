"""Cria usuarios novos com senha PROVISORIA e gera o arquivo com os acessos para voce enviar a cada pessoa.

    python gerar_acessos_iniciais.py Carlos "Maria Souza"                 # senha provisoria diferente para cada um
    python gerar_acessos_iniciais.py Carlos Joao --mesma-senha            # voce digita UMA senha provisoria para todos
    python gerar_acessos_iniciais.py Carlos --monitor carlos              # carlos tambem acessa o monitor de margem
    python gerar_acessos_iniciais.py Joao --redefinir                     # quem ja existe: troca por uma nova provisoria

Cada pessoa e obrigada a criar a propria senha no primeiro acesso (monitor e atendimento usam o mesmo login).
Quem ja existe NAO e alterado, a menos que voce use --redefinir. As senhas ficam so no arquivo gerado
(acessos_primeiro_acesso.txt, que o git ignora) e no banco apenas como hash: apague o arquivo depois de enviar.
Antes da primeira vez, rode no Supabase o SQL supabase_atendimento_usuarios_trocar_senha.sql.
Precisa do .env com SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
import unicodedata

from dotenv import load_dotenv

from atendimento.acesso_monitor import URL_ATENDIMENTO
from atendimento.auth import SENHA_MINIMA, SenhaFraca, hash_senha, normalizar_usuario
from atendimento.painel_ui import URL_MONITOR
from atendimento.repositorio import RepoSupabase

ARQUIVO = "acessos_primeiro_acesso.txt"
_ALFABETO = "abcdefghjkmnpqrstuvwxyz23456789"  # sem letras e numeros que se confundem (0 o 1 l i)


def gerar_senha_provisoria(grupos: int = 3, tamanho: int = 4) -> str:
    """Ex.: 'k7mq-p4xt-b9ne' (so minusculas e numeros, facil de digitar no celular)."""
    return "-".join("".join(secrets.choice(_ALFABETO) for _ in range(tamanho)) for _ in range(grupos))


def login_do_nome(nome: str) -> str:
    """'João Silva' -> 'joao' (primeiro nome, sem acento)."""
    primeiro = (nome or "").strip().split(" ")[0]
    sem_acento = unicodedata.normalize("NFKD", primeiro).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9._-]", "", normalizar_usuario(sem_acento))


def texto_para_enviar(nome: str, login: str, senha: str) -> str:
    return (
        f"Olá, {nome.split(' ')[0]}! Seu acesso ao sistema da Amo:\n"
        f"Usuário: {login}\n"
        f"Senha provisória: {senha}\n\n"
        f"Atendimento: {URL_ATENDIMENTO}\n"
        f"Monitor de margem: {URL_MONITOR} (só se você recebeu acesso)\n\n"
        "No primeiro acesso o sistema pede para você criar a sua própria senha. "
        "O mesmo usuário e senha valem nos dois endereços. Não compartilhe com ninguém."
    )


def preparar(repo, nomes: list[str], monitor: set[str], senha_unica: str | None, redefinir: bool,
             gerar=gerar_senha_provisoria) -> tuple[list[dict], list[str]]:
    """Cria (ou redefine) os usuarios. Devolve (acessos criados, avisos). Nunca altera quem ja existe sem --redefinir."""
    acessos, avisos = [], []
    for nome in nomes:
        login = login_do_nome(nome)
        if len(login) < 3:
            avisos.append(f"'{nome}': nao consegui montar um usuario (use pelo menos 3 letras).")
            continue
        existente = repo.obter_usuario(login)
        if existente and not redefinir:
            avisos.append(f"'{login}' ja existe: nao alterei (use --redefinir para dar uma senha provisoria nova).")
            continue
        senha = senha_unica or gerar()
        hash_ = hash_senha(senha)
        if existente:
            repo.atualizar_usuario(login, senha_hash=hash_, trocar_senha=True, ativo=True)
        else:
            repo.salvar_usuario(login, nome.strip(), hash_, None, False, acesso_atendimento=True,
                                acesso_monitor=login in monitor, admin=False, trocar_senha=True)
        acessos.append({"nome": nome.strip(), "login": login, "senha": senha, "novo": existente is None,
                        "monitor": login in monitor or bool(existente and existente.get("acesso_monitor"))})
    return acessos, avisos


def texto_para_o_grupo(acessos: list[dict]) -> str:
    linhas = ["Pessoal, seguem os acessos ao sistema da Amo (atendimento e monitor de margem):", ""]
    linhas += [f"• {a['nome'].split(' ')[0]} → usuário: {a['login']} · senha provisória: {a['senha']}" for a in acessos]
    linhas += ["", f"Atendimento: {URL_ATENDIMENTO}", f"Monitor de margem: {URL_MONITOR} (só quem recebeu acesso)", "",
               "No primeiro acesso o sistema pede para criar a sua própria senha: entre só com o SEU usuário e troque a senha "
               "logo, porque a provisória fica visível neste grupo. O mesmo usuário e senha valem nos dois endereços."]
    return "\n".join(linhas)


def escrever_arquivo(caminho: str, acessos: list[dict]) -> None:
    linhas = ["ACESSOS DE PRIMEIRO USO - confidencial. Apague este arquivo depois de enviar.",
              "Cada pessoa cria a propria senha ao entrar pela primeira vez.", ""]
    if len(acessos) > 1:
        linhas += ["=" * 60, "MENSAGEM UNICA PARA O GRUPO (copie e cole)", "-" * 60, texto_para_o_grupo(acessos), "",
                   "(Se preferir, mande a mensagem individual de cada pessoa, abaixo: assim ninguem ve a senha dos outros.)", ""]
    for a in acessos:
        linhas += ["=" * 60, f"{a['nome']}   (usuario: {a['login']}  |  senha provisoria: {a['senha']})",
                   "Monitor de margem: " + ("sim" if a["monitor"] else "nao"), "-" * 60,
                   "Mensagem pronta para copiar e enviar:", "", texto_para_enviar(a["nome"], a["login"], a["senha"]), ""]
    with open(caminho, "w", encoding="utf-8") as f:
        f.write("\n".join(linhas))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("nomes", nargs="+", help='nomes das pessoas (o usuario e o primeiro nome, sem acento)')
    ap.add_argument("--monitor", nargs="*", default=[], metavar="USUARIO", help="usuarios que tambem acessam o monitor de margem")
    ap.add_argument("--mesma-senha", action="store_true", help="usar uma unica senha provisoria para todos (voce digita)")
    ap.add_argument("--redefinir", action="store_true", help="quem ja existe recebe nova senha provisoria")
    ap.add_argument("--saida", default=ARQUIVO)
    args = ap.parse_args(argv)

    senha_unica = None
    if args.mesma_senha:
        senha_unica = input(f"Senha provisoria igual para todos (minimo {SENHA_MINIMA} caracteres; aparece na tela): ").strip()
        os.system("cls" if os.name == "nt" else "clear")
    load_dotenv()
    repo = RepoSupabase()
    try:
        acessos, avisos = preparar(repo, args.nomes, {normalizar_usuario(u) for u in args.monitor}, senha_unica, args.redefinir)
    except SenhaFraca as exc:
        print(f"Senha provisoria invalida: {exc}")
        return 1
    except Exception as exc:
        if "trocar_senha" in str(getattr(getattr(exc, "response", None), "text", "")) or "trocar_senha" in str(exc):
            print("Falta rodar no Supabase o SQL supabase_atendimento_usuarios_trocar_senha.sql (e depois repita este comando).")
            return 1
        raise
    for aviso in avisos:
        print("Aviso:", aviso)
    if not acessos:
        print("Nada foi criado.")
        return 1
    escrever_arquivo(args.saida, acessos)
    print(f"Criado(s): {', '.join(a['login'] for a in acessos)}.")
    print(f"Os acessos estao em {os.path.abspath(args.saida)} (apague depois de enviar).")
    if os.name == "nt":
        os.startfile(os.path.abspath(args.saida))  # abre no Bloco de Notas
    return 0


if __name__ == "__main__":
    sys.exit(main())
