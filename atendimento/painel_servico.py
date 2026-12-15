"""Acoes do painel. Toda funcao exige um usuario autenticado (resultado de auth.autenticar): sem ele,
levanta AcessoNegado (status 403). A interface (painel_ui.py) so chama estas funcoes, entao nenhuma
tela consegue alterar dado sem passar pela checagem."""

from __future__ import annotations

import re
import unicodedata

from atendimento import checagens
from atendimento.auth import SenhaFraca, e_admin, hash_senha, normalizar_telefone, normalizar_usuario
from atendimento.modelos import CATEGORIA_NUNCA_AUTO, CATEGORIAS, CATEGORIAS_SO_CODIGO, LIMITE_CARACTERES, categorias_do
from atendimento.repositorio import agora_iso


class AcessoNegado(PermissionError):
    status_http = 403


class ErroAcao(ValueError):
    """Acao invalida (mensagem inexistente, ja resolvida, texto fora do limite...)."""


def exigir_login(usuario: dict | None) -> dict:
    if not usuario or not usuario.get("usuario"):
        raise AcessoNegado("Login necessario")
    return usuario


def _mensagem_aberta(repo, id_: int) -> dict:
    m = repo.obter_mensagem(id_)
    if not m:
        raise ErroAcao("Mensagem nao encontrada")
    if m["status"] not in ("pendente", "erro"):
        raise ErroAcao(f"Esta mensagem ja foi resolvida (status: {m['status']})")
    return m


def _anotar(m: dict, usuario: dict, campo: str) -> dict:
    contexto = dict(m.get("contexto") or {})
    agente = dict(contexto.get("agente") or {})
    agente[campo] = usuario["usuario"]
    agente[f"{campo}_em"] = agora_iso()
    contexto["agente"] = agente
    return contexto


def avisos_do_texto(texto: str, canal: str) -> list[str]:
    """Alertas (nao bloqueiam) sobre o texto que a pessoa vai enviar."""
    avisos = []
    limite = LIMITE_CARACTERES[canal]
    if len(texto.strip()) > limite:
        avisos.append(f"Texto acima do limite do canal ({len(texto.strip())}/{limite} caracteres)")
    rotulos = {
        checagens.PRECO: "cita preco, cupom ou desconto", checagens.LINK: "contem link",
        checagens.CULPA: "parece assumir culpa", checagens.FORA_DA_PLATAFORMA: "leva o cliente para fora da plataforma",
        checagens.FRASE_PROIBIDA: "usa frase proibida",
    }
    avisos.extend(f"Atencao: {rotulos[f]}" for f in checagens.checar(texto, canal) if f in rotulos)
    return avisos


def aprovar(repo, usuario: dict | None, id_: int, texto_final: str, categoria_final: str) -> None:
    """Aprova a resposta (com ou sem edicao). Quem envia e o robo na VM no proximo ciclo.
    `editada` fica verdadeiro se o texto ou a categoria mudaram em relacao ao que o Claude sugeriu."""
    usuario = exigir_login(usuario)
    m = _mensagem_aberta(repo, id_)
    texto = (texto_final or "").strip()
    if not texto:
        raise ErroAcao("A resposta nao pode ficar vazia")
    limite = LIMITE_CARACTERES[m["canal"]]
    if len(texto) > limite:
        raise ErroAcao(f"A resposta tem {len(texto)} caracteres e o limite deste canal e {limite}")
    if categoria_final not in categorias_do(repo):
        raise ErroAcao("Categoria invalida")
    editada = texto != (m.get("rascunho") or "").strip() or categoria_final != (m.get("categoria_sugerida") or m.get("categoria"))
    repo.atualizar_mensagem(
        id_, status="aprovada", resposta_final=texto, categoria=categoria_final, editada=editada, erro=None,
        contexto=_anotar(m, usuario, "aprovado_por"),
    )


def situacao_do_aprendizado(m: dict, texto: str, categoria: str) -> tuple[str, str]:
    """(nivel, mensagem) do que o agente aprende se a pessoa aprovar AGORA com este texto e esta categoria.
    nivel: 'sem_texto' | 'sem_categoria' | 'editada' | 'aprovada' | 'categoria_trocada'. Espelha aprovar() + registrar_exemplo()."""
    texto = (texto or "").strip()
    if not texto:
        return "sem_texto", "Escreva a resposta para poder enviar."
    if categoria == CATEGORIA_NUNCA_AUTO:
        return "sem_categoria", ('Categoria "outro" envia a resposta, mas NÃO ensina o agente. '
                                 "Escolha o tipo da pergunta abaixo para ele aprender com ela.")
    sugerida = m.get("categoria_sugerida") or m.get("categoria")
    if texto != (m.get("rascunho") or "").strip():
        return "editada", ("Você mudou a resposta: ao enviar, o agente guarda a SUA versão como exemplo da categoria "
                           f"“{categoria.replace('_', ' ')}” (vale mais que os outros exemplos).")
    if categoria != sugerida:
        return "categoria_trocada", ("Você mudou a categoria: ao enviar, o agente aprende que esta pergunta é "
                                     f"“{categoria.replace('_', ' ')}”.")
    return "aprovada", "Sem alterações: ao enviar, o agente guarda esta resposta como exemplo aprovado."


def descartar(repo, usuario: dict | None, id_: int) -> None:
    """Nao responde (ex.: ja resolvido direto no app do marketplace)."""
    usuario = exigir_login(usuario)
    m = _mensagem_aberta(repo, id_)
    repo.atualizar_mensagem(id_, status="descartada", resolvido_em=agora_iso(), contexto=_anotar(m, usuario, "descartado_por"))


def voltar_para_revisar(repo, usuario: dict | None, categoria: str) -> None:
    """Tira a categoria do envio automatico. O inverso (promover) so acontece pela regra de acerto."""
    exigir_login(usuario)
    if categoria == CATEGORIA_NUNCA_AUTO:
        return
    repo.definir_modo(categoria, "revisar")


def liberar_automatico(repo, usuario: dict | None, categoria: str) -> None:
    """Decisao do administrador: a categoria passa a responder sozinha SEM esperar as revisoes minimas.
    Continuam valendo a confianca minima, a nota interna vazia e as checagens de texto em cada resposta."""
    usuario = exigir_login(usuario)
    if not usuario.get("admin"):
        raise AcessoNegado("So o administrador libera uma categoria para responder sozinha")
    if categoria == CATEGORIA_NUNCA_AUTO or categoria not in categorias_do(repo):
        raise ErroAcao("Esta categoria nunca responde sozinha")
    repo.definir_modo(categoria, "auto")


def resumo_treino(repo, usuario: dict | None, config) -> list[dict]:
    """Uma linha por categoria: modo, revisoes, % sem edicao e quanto falta para a promocao."""
    exigir_login(usuario)
    modos, contagens = repo.obter_modos(), repo.contagens_treino()
    linhas = []
    for cat in categorias_do(repo):
        c = contagens.get(cat, {"revisoes": 0, "sem_edicao": 0})
        taxa = c["sem_edicao"] / c["revisoes"] if c["revisoes"] else None
        linhas.append({
            "categoria": cat, "modo": modos[cat], "revisoes": c["revisoes"], "sem_edicao": c["sem_edicao"],
            "taxa": taxa, "faltam": max(0, config.min_revisoes - c["revisoes"]),
            "promovivel": cat != CATEGORIA_NUNCA_AUTO,
        })
    return linhas


def historico(repo, usuario: dict | None, limite: int = 100) -> list[dict]:
    exigir_login(usuario)
    return repo.listar_mensagens(["enviada", "enviada_auto", "descartada", "aprovada"], limite, recentes=True)


def indicadores(repo, usuario: dict | None, periodo_pendencias: str = "hoje") -> dict:
    """Autonomia do agente (hoje, 7 e 30 dias) e pendencias da fila; ver atendimento/metricas.py."""
    from atendimento import metricas

    exigir_login(usuario)
    if periodo_pendencias not in metricas.PERIODOS:
        periodo_pendencias = "hoje"
    linhas = repo.resumo_mensagens(desde=metricas.inicio_do_periodo("30d"))
    return metricas.calcular(linhas, repo.contar_abertas(), periodo_pendencias)


def respostas_automaticas(repo, usuario: dict | None, periodo: str = "7d", canal: str | None = None, limite: int = 300) -> list[dict]:
    """Respostas que o robo enviou sozinho (mais novas primeiro). periodo: hoje, 7d, 30d ou 'tudo'."""
    from atendimento import metricas

    exigir_login(usuario)
    itens = repo.listar_mensagens("enviada_auto", 1000, recentes=True)
    if canal:
        itens = [m for m in itens if m["canal"] == canal]
    if periodo in metricas.PERIODOS:
        inicio = metricas.inicio_do_periodo(periodo)
        itens = [m for m in itens if (metricas.quando(m.get("criado_em")) or inicio) >= inicio]
    return itens[:limite]


def fila(repo, usuario: dict | None) -> list[dict]:
    from atendimento.fila import listar_fila

    exigir_login(usuario)
    return listar_fila(repo)


def criar_categoria(repo, usuario: dict | None, rotulo: str) -> str:
    """Qualquer pessoa logada cria um assunto novo (ex.: 'Cancelamento de pedido'). Devolve o codigo dele.
    Comeca em 'revisar' como todos os outros; o agente passa a usa-lo e a aprender dentro dele."""
    usuario = exigir_login(usuario)
    rotulo = " ".join((rotulo or "").split())
    if not 3 <= len(rotulo) <= 40:
        raise ErroAcao("Dê um nome de 3 a 40 letras para o assunto")
    codigo = re.sub(r"[^a-z0-9]+", "_", unicodedata.normalize("NFKD", rotulo.lower()).encode("ascii", "ignore").decode()).strip("_")
    if len(codigo) < 3 or codigo in CATEGORIAS:
        raise ErroAcao("Esse nome já existe ou não é válido; escolha outro")
    if codigo in categorias_do(repo):
        raise ErroAcao("Esse assunto já existe: escolha-o na lista")
    try:
        repo.criar_categoria_extra(codigo, rotulo, usuario.get("usuario") or "")
    except ValueError as exc:
        raise ErroAcao(str(exc)) from exc
    except Exception as exc:
        raise ErroAcao("Não consegui criar o assunto. Falta rodar o SQL de categorias no Supabase? "
                       f"({type(exc).__name__})") from exc
    return codigo


def evolucao_treino(repo, usuario: dict | None, config) -> dict:
    """Um numero so para acompanhar o treino: progresso medio dos assuntos que podem ficar automaticos
    (cada um vale revisoes/minimo, ate 100%; os ja liberados valem 100%). 'sem_conteudo' e 'outro' ficam de fora."""
    linhas = [l for l in resumo_treino(repo, usuario, config) if l["promovivel"] and l["categoria"] not in CATEGORIAS_SO_CODIGO]
    if not linhas:
        return {"progresso": 0.0, "autonomos": 0, "total": 0, "proximo": None}
    minimo = max(1, config.min_revisoes)
    partes = [1.0 if l["modo"] == "auto" else min(l["revisoes"] / minimo, 1.0) for l in linhas]
    candidatos = [l for l in linhas if l["modo"] != "auto" and l["revisoes"] > 0]
    proximo = min(candidatos, key=lambda l: (l["faltam"], -(l["taxa"] or 0))) if candidatos else None
    return {"progresso": sum(partes) / len(partes), "autonomos": sum(1 for l in linhas if l["modo"] == "auto"),
            "total": len(linhas), "proximo": proximo, "minimo": minimo}


def ensinar(repo, usuario: dict | None, familia: str, categoria: str, pergunta: str, resposta: str) -> None:
    """A equipe escreve uma pergunta de cliente e a resposta certa; vira exemplo 'editado' (o que mais pesa no prompt).
    Nao envia nada a ninguem."""
    exigir_login(usuario)
    if familia not in ("shopee", "ml"):
        raise ErroAcao("Escolha Shopee ou Mercado Livre")
    if categoria not in categorias_do(repo) or categoria == "outro":
        raise ErroAcao("Escolha uma categoria (nao vale 'outro')")
    pergunta, resposta = (pergunta or "").strip(), (resposta or "").strip()
    if not pergunta or not resposta:
        raise ErroAcao("Preencha a pergunta e a resposta")
    canal = "shopee" if familia == "shopee" else "ml_pergunta"
    if len(resposta) > LIMITE_CARACTERES[canal]:
        raise ErroAcao(f"A resposta tem {len(resposta)} caracteres e o limite e {LIMITE_CARACTERES[canal]}")
    if len(pergunta) > 400:
        raise ErroAcao("A pergunta esta longa demais (maximo 400 caracteres)")
    for texto in (pergunta, resposta):
        if re.search(r"\d{5,}|@|https?://|www\.", texto):
            raise ErroAcao("Tire telefone, e-mail, link e numeros longos (pedido, CPF) do texto")
    if any(f in (checagens.FORA_DA_PLATAFORMA, checagens.PRECO, checagens.LINK) for f in checagens.checar(resposta, canal)):
        raise ErroAcao("A resposta leva o cliente para fora da plataforma ou cita preco/link; reescreva")
    repo.inserir_exemplo(categoria, familia, pergunta, resposta, "editado")


# ---------------------------------------------------------------- usuarios (so administradores)

def _admin_atual(repo, usuario: dict | None) -> dict:
    """Confere no banco (a sessao pode estar velha): precisa estar ativo e ser administrador."""
    usuario = exigir_login(usuario)
    atual = repo.obter_usuario(usuario["usuario"])
    if not atual or not atual.get("ativo", True) or not e_admin(atual):
        raise AcessoNegado("Somente administradores")
    return atual


def listar_usuarios(repo, usuario: dict | None) -> list[dict]:
    _admin_atual(repo, usuario)
    return [{k: v for k, v in u.items() if k != "senha_hash"} for u in sorted(repo.listar_usuarios(so_ativos=False), key=lambda u: u["usuario"])]


_LOGIN_VALIDO = re.compile(r"^[a-z0-9._-]{3,30}$")


def salvar_usuario(repo, usuario: dict | None, login: str, nome: str, senha: str | None, telefone: str | None,
                   atendimento: bool, monitor: bool, admin: bool, ativo: bool = True, exigir_troca: bool = False) -> str:
    """Cria (senha obrigatoria) ou edita (senha em branco = mantem). Devolve o que foi feito, em texto."""
    eu = _admin_atual(repo, usuario)
    login = normalizar_usuario(login)
    if not _LOGIN_VALIDO.match(login):
        raise ErroAcao("Login: 3 a 30 letras minusculas, numeros, ponto, hifen ou sublinhado (sem espacos)")
    if not (nome or "").strip():
        raise ErroAcao("Informe o nome")
    tel = None
    if (telefone or "").strip():
        tel = normalizar_telefone(telefone)
        if tel is None:
            raise ErroAcao("Telefone invalido (use DDD + numero, ex.: (11) 91234-5678)")
    existente = repo.obter_usuario(login)
    if login == eu["usuario"] and (not admin or not ativo or not atendimento):
        raise ErroAcao("Voce nao pode tirar o proprio acesso de administrador nem se desativar")
    if existente is None and not senha:
        raise ErroAcao("Defina uma senha para o novo usuario")
    campos = dict(acesso_atendimento=atendimento, acesso_monitor=monitor, admin=admin)
    if existente is None or senha:  # senha definida pelo administrador: pode exigir que a pessoa crie a propria
        if exigir_troca:
            campos["trocar_senha"] = True
        elif existente is not None and "trocar_senha" in existente:
            campos["trocar_senha"] = False
    try:
        if existente is None or senha:
            repo.salvar_usuario(login, nome.strip(), hash_senha(senha) if senha else existente["senha_hash"], tel,
                                tel is not None, **campos)
            if not ativo:
                repo.atualizar_usuario(login, ativo=False)
            return "Usuario criado." if existente is None else "Usuario atualizado e senha trocada."
        repo.atualizar_usuario(login, nome=nome.strip(), telefone=tel, avisar=tel is not None, ativo=ativo, **campos)
        return "Usuario atualizado."
    except SenhaFraca as exc:
        raise ErroAcao(str(exc)) from exc


_BLOQUEIOS_ML = {
    "blocked_by_claim": "O Mercado Livre bloqueou o chat porque há uma reclamação ou mediação aberta nesta compra.",
    "blocked_by_buyer": "O comprador bloqueou as mensagens desta compra.",
    "blocked_by_refund": "O Mercado Livre bloqueou o chat porque a compra foi reembolsada.",
}


def palavras_nunca_aceitas(repo, usuario: dict | None, texto: str, canal: str, limite: int = 500) -> list[str]:
    """Palavras do texto que NAO aparecem em nenhuma resposta ja enviada com sucesso neste canal: as suspeitas quando a
    plataforma barra uma mensagem por palavra proibida (ela nao diz qual). Vazio se nao ha historico para comparar."""
    import unicodedata

    exigir_login(usuario)

    def palavras(s: str) -> list[str]:
        sem_acento = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode("ascii").lower()
        return re.findall(r"[a-z]{4,}", sem_acento)

    aceitas = set()
    for m in repo.listar_mensagens(["enviada", "enviada_auto"], limite, recentes=True):
        if m["canal"] == canal and m.get("resposta_final"):
            aceitas.update(palavras(m["resposta_final"]))
    if not aceitas:
        return []
    vistas: list[str] = []
    for original, norm in zip(re.findall(r"[A-Za-zÀ-ÿ]{4,}", texto or ""), palavras(texto)):
        if norm not in aceitas and original.lower() not in vistas:
            vistas.append(original.lower())
    return vistas


def explicar_erro_envio(erro: str | None) -> tuple[str, bool]:
    """(texto para a equipe, True se reenviar nao adianta e o certo e descartar)."""
    erro = erro or ""
    for codigo, texto in _BLOQUEIOS_ML.items():
        if codigo in erro:
            return texto + " Resolva pela reclamação no próprio Mercado Livre e use Descartar aqui.", True
    if "message_is_censored" in erro:
        return ("A Shopee barrou esta mensagem por conter uma palavra da lista proibida dela (a Shopee não diz qual). "
                "Deixe o texto mais curto e simples, no estilo dos modelos da loja, e aprove de novo."), False
    if "blocked_" in erro:
        return "O Mercado Livre bloqueou o chat desta compra (reclamação, reembolso ou bloqueio do comprador). Resolva no próprio Mercado Livre e use Descartar aqui.", True
    return f"Falha no envio: {erro or 'erro desconhecido'}. Revise e aprove de novo para reenviar.", False


def ensinar_sobre_produto(repo, usuario: dict | None, id_: int, nota: str) -> None:
    """Guarda um fato sobre o anuncio desta pergunta (ex.: 'material: couro legitimo') e apaga o rascunho atual:
    o robo recoleta a pergunta e refaz a resposta ja com a nota. Vale para as proximas perguntas do mesmo anuncio."""
    usuario = exigir_login(usuario)
    m = _mensagem_aberta(repo, id_)
    item_id = str(((m.get("contexto") or {}).get("item_id")) or "")
    if not item_id:
        raise ErroAcao("Esta mensagem nao tem anuncio associado; use 'Aprovar' com a resposta corrigida")
    nota = (nota or "").strip()
    if not nota:
        raise ErroAcao("Escreva a informacao sobre o produto")
    if len(nota) > 500:
        raise ErroAcao("A nota esta longa demais (maximo 500 caracteres)")
    if re.search(r"\d{8,}|@|https?://|www\.", nota):
        raise ErroAcao("Tire telefone, e-mail e link da nota")
    repo.salvar_nota_produto(item_id, nota, usuario["usuario"])
    repo.remover_mensagem_aberta(id_)
