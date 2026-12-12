"""Teste de conexao do agente de atendimento: SO LEITURA. Rode na VM (la ficam os tokens):

    python -m atendimento.teste_conexao                 # todas as contas
    python -m atendimento.teste_conexao --canal ml      # so Mercado Livre
    python -m atendimento.teste_conexao --conta shopee_1 --amostra 3

O que faz: confere token e permissoes, le o que esta esperando resposta e compara os NOMES DOS CAMPOS
que a API devolve com os que o robo usa. O que NAO faz: enviar, responder, marcar como lida de proposito
(o cliente passa por um filtro que so deixa metodos de leitura; ver SomenteLeitura).

Privacidade: a saida mostra so nomes de campo, tipos e quantidades. Nenhum texto, nome, id ou
telefone de cliente e impresso, entao o resultado pode ser colado no chat.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from dataclasses import dataclass, field

from atendimento.canais.base import ErroEnvio
from atendimento.canais.mercadolivre import ColetorML, montar_entrada_mensagem
from atendimento.canais.shopee import montar_entrada
from atendimento.config import Config

# Campos cujo VALOR e seguro mostrar (enumeracoes da API, nunca dado de pessoa).
VALORES_LIBERADOS = {"message_type", "status", "tag", "role", "type", "content_type", "message_source"}

# Cada item e uma lista de alternativas: basta uma existir. Sao os campos que o robo le.
ESPERADO_ML_PERGUNTA = [("id",), ("text",), ("item_id",), ("from.id",)]
ESPERADO_ML_NAO_LIDA = [("resource",)]
ESPERADO_ML_MENSAGEM = [("id",), ("from.user_id", "from.id"), ("text", "text.plain"),
                        ("message_date.created", "message_date.received")]
ESPERADO_SHOPEE_CONVERSA = [("conversation_id",), ("to_id",)]
ESPERADO_SHOPEE_MENSAGEM = [("message_id",), ("from_id",), ("message_type",), ("content.text",),
                            ("created_timestamp",)]

MAX_LINHAS_CAMPOS = 40


# ---------------------------------------------------------------- seguranca: so leitura

class SomenteLeitura:
    """Embrulha o cliente do marketplace e so deixa passar metodos de leitura. Qualquer outro
    (enviar, responder, marcar como lida, requisicao generica) levanta PermissionError."""

    PERMITIDOS = frozenset({
        "obter_seller_id", "listar_perguntas_sem_resposta", "listar_mensagens_nao_lidas", "obter_mensagens",
        "obter_item", "listar_conversas_nao_lidas", "obter_mensagens_conversa",
    })

    def __init__(self, cliente):
        object.__setattr__(self, "_cliente", cliente)

    def __getattr__(self, nome):
        if nome not in self.PERMITIDOS:
            raise PermissionError(f"Teste de conexao e somente leitura: '{nome}' bloqueado")
        metodo = getattr(self._cliente, nome)
        if nome == "obter_mensagens":  # nunca marca como lida de proposito
            return lambda resource, marcar_lida=False: metodo(resource, marcar_lida=False)
        return metodo

    def __setattr__(self, nome, valor):
        raise PermissionError("Cliente somente leitura")


# ---------------------------------------------------------------- estrutura sem conteudo

def achatar(valor, prefixo: str = "", chave: str = ""):
    """Gera (caminho, tipo, valor_liberado) para cada campo. Nunca devolve valor de texto livre."""
    if isinstance(valor, dict):
        if not valor and prefixo:
            yield prefixo, "objeto vazio", None
        for k, v in valor.items():
            yield from achatar(v, f"{prefixo}.{k}" if prefixo else str(k), str(k))
    elif isinstance(valor, list):
        if not valor:
            yield prefixo, "lista vazia", None
        for v in valor[:3]:
            yield from achatar(v, prefixo + "[]", chave)
    elif isinstance(valor, bool):
        yield prefixo, "booleano", None
    elif isinstance(valor, (int, float)):
        yield prefixo, "numero", None
    elif valor is None:
        yield prefixo, "nulo", None
    else:
        yield prefixo, "texto", (str(valor)[:40] if chave in VALORES_LIBERADOS else None)


def resumir_campos(itens: list) -> dict[str, dict]:
    campos: dict[str, dict] = {}
    for item in itens:
        if not isinstance(item, dict):
            continue
        vistos = set()
        for caminho, tipo, liberado in achatar(item):
            c = campos.setdefault(caminho, {"tipos": set(), "itens": 0, "valores": set()})
            c["tipos"].add(tipo)
            if caminho not in vistos:
                c["itens"] += 1
                vistos.add(caminho)
            if liberado is not None:
                c["valores"].add(liberado)
    return campos


def descrever_campos(campos: dict[str, dict], total: int) -> list[str]:
    linhas = []
    for caminho in sorted(campos)[:MAX_LINHAS_CAMPOS]:
        c = campos[caminho]
        txt = f"  {caminho}: {'/'.join(sorted(c['tipos']))}"
        if c["valores"]:
            txt += " = " + ", ".join(sorted(c["valores"]))
        if c["itens"] < total:
            txt += f"  (so em {c['itens']} de {total})"
        linhas.append(txt)
    if len(campos) > MAX_LINHAS_CAMPOS:
        linhas.append(f"  ... e mais {len(campos) - MAX_LINHAS_CAMPOS} campos")
    return linhas


def conferir(campos: dict[str, dict], esperados: list[tuple[str, ...]]) -> list[str]:
    return [f"campo que o robo usa NAO apareceu: {' ou '.join(alts)}"
            for alts in esperados if not any(a in campos for a in alts)]


def mascarar(texto: str) -> str:
    """Tira numeros longos (ids) de mensagens de erro e limita o tamanho."""
    return re.sub(r"\d{6,}", "N", str(texto))[:300]


def dica_erro(exc: Exception) -> str:
    t = str(exc).lower()
    if isinstance(exc, KeyError):
        return f"faltam variaveis no .env: {exc}"
    if "nenhum token salvo" in t:
        return "conta ainda nao autorizada: rode a autorizacao (--auth-url / --exchange-code) desta conta"
    if "403" in t or "forbidden" in t or "permission" in t or "not_authorized" in t or "no_permission" in t:
        return "sem permissao: o app desta conta provavelmente nao tem o modulo de mensagens/chat liberado"
    if "401" in t or "invalid_token" in t or "error_auth" in t or "access_token" in t or "invalid_access" in t:
        return "token recusado: renove a autorizacao da conta"
    if "timeout" in t or "connection" in t:
        return "falha de rede ao falar com o marketplace"
    return "veja a mensagem acima"


# ---------------------------------------------------------------- resultado

@dataclass
class Passo:
    nome: str
    estado: str = "ok"  # ok | atencao | falhou
    linhas: list[str] = field(default_factory=list)

    def piorar(self, estado: str) -> None:
        ordem = {"ok": 0, "atencao": 1, "falhou": 2}
        if ordem[estado] > ordem[self.estado]:
            self.estado = estado


def _falha(passo: Passo, exc: Exception) -> Passo:
    passo.piorar("falhou")
    passo.linhas += [f"{type(exc).__name__}: {mascarar(exc)}", f"-> {dica_erro(exc)}"]
    return passo


def _padrao_recurso(resource: str) -> str:
    return re.sub(r"\d+", "N", resource)


# ---------------------------------------------------------------- Mercado Livre

def _ml_perguntas(c: SomenteLeitura, conta: str, agente_id: str) -> Passo:
    p = Passo("perguntas publicas")
    try:
        qs = c.listar_perguntas_sem_resposta()
    except Exception as exc:
        return _falha(p, exc)
    p.linhas.append(f"{len(qs)} pergunta(s) sem resposta agora")
    if not qs:
        p.piorar("atencao")
        p.linhas.append("sem pergunta para olhar: estrutura NAO conferida (rode de novo quando houver uma)")
        return p
    campos = resumir_campos(qs)
    p.linhas += descrever_campos(campos, len(qs))
    for aviso in conferir(campos, ESPERADO_ML_PERGUNTA):
        p.piorar("atencao")
        p.linhas.append(f"ATENCAO: {aviso}")
    try:
        entradas = ColetorML(c, conta, agente_id).coletar_perguntas()
        p.linhas.append(f"o robo montaria {len(entradas)} de {len(qs)} pergunta(s)")
    except Exception as exc:
        p.piorar("falhou")
        p.linhas.append(f"montagem da entrada falhou: {type(exc).__name__}: {mascarar(exc)}")
    return p


def _ml_mensagens(c: SomenteLeitura, conta: str, vendedor: str, amostra: int, agente_id: str) -> Passo:
    p = Passo("mensagens pos-venda")
    try:
        nao_lidas = c.listar_mensagens_nao_lidas()
    except Exception as exc:
        return _falha(p, exc)
    total = sum(int(i.get("count") or 0) for i in nao_lidas)
    p.linhas.append(f"{len(nao_lidas)} conversa(s) com mensagem nao lida ({total} mensagem(ns))")
    if not nao_lidas:
        p.piorar("atencao")
        p.linhas.append("sem conversa para olhar: estrutura da mensagem NAO conferida "
                        "(peca uma mensagem de teste de outra conta e rode de novo)")
        return p
    campos_lista = resumir_campos(nao_lidas)
    p.linhas += descrever_campos(campos_lista, len(nao_lidas))
    for aviso in conferir(campos_lista, ESPERADO_ML_NAO_LIDA):
        p.piorar("atencao")
        p.linhas.append(f"ATENCAO: {aviso}")
    padroes = sorted({_padrao_recurso(str(i.get("resource", ""))) for i in nao_lidas})
    p.linhas.append("formato do recurso: " + ", ".join(padroes))
    if any("/conversations/" in x for x in padroes) and not agente_id:
        p.piorar("atencao")
        p.linhas.append("ATENCAO: ha conversa mediada e ML_AGENT_USER_ID nao esta definido; o robo nao responderia essas")

    mensagens_todas: list[dict] = []
    for item in nao_lidas[:amostra]:
        resource = item.get("resource")
        if not resource:
            continue
        try:
            corpo = c.obter_mensagens(resource)
        except Exception as exc:
            _falha(p, exc)
            continue
        if "messages" not in corpo and "results" not in corpo:
            p.piorar("atencao")
            p.linhas.append(f"ATENCAO: resposta sem 'messages' nem 'results'; chaves: {sorted(corpo)}")
        mensagens = corpo.get("messages") or corpo.get("results") or []
        mensagens_todas += mensagens
        try:
            entrada = montar_entrada_mensagem(conta, resource, mensagens, vendedor, agente_id)
            p.linhas.append("o robo montaria uma entrada desta conversa: " + ("sim" if entrada else "nao (ultima mensagem nao e do cliente ou sem texto)"))
        except ErroEnvio as exc:
            p.piorar("atencao")
            p.linhas.append(f"ATENCAO: {mascarar(exc)}")
        # O ponto mais importante: ler NAO pode ter marcado a conversa como lida.
        try:
            depois = {i.get("resource") for i in c.listar_mensagens_nao_lidas()}
        except Exception as exc:
            _falha(p, exc)
            break
        if resource not in depois:
            p.piorar("falhou")
            p.linhas.append("FALHOU: ler a conversa a MARCOU como lida (mark_as_read=false nao foi respeitado). "
                            "O robo perderia mensagens se caisse entre ler e gravar. Parei a leitura por aqui.")
            break
        p.linhas.append("ler nao marcou como lida (confirmado)")
    if mensagens_todas:
        campos = resumir_campos(mensagens_todas)
        p.linhas.append(f"campos das {len(mensagens_todas)} mensagem(ns) lida(s):")
        p.linhas += descrever_campos(campos, len(mensagens_todas))
        for aviso in conferir(campos, ESPERADO_ML_MENSAGEM):
            p.piorar("atencao")
            p.linhas.append(f"ATENCAO: {aviso}")
    return p


def testar_ml(conta: str, cliente, amostra: int, agente_id: str) -> list[Passo]:
    c = SomenteLeitura(cliente)
    login = Passo("login e token")
    try:
        vendedor = str(c.obter_seller_id())
        login.linhas.append("token valido e vendedor identificado")
    except Exception as exc:
        return [_falha(login, exc)]
    return [login, _ml_perguntas(c, conta, agente_id), _ml_mensagens(c, conta, vendedor, amostra, agente_id)]


# ---------------------------------------------------------------- Shopee

def testar_shopee(loja: str, cliente, amostra: int) -> list[Passo]:
    c = SomenteLeitura(cliente)
    lista = Passo("conversas do chat")
    try:
        conversas = c.listar_conversas_nao_lidas(page_size=25)
    except Exception as exc:
        return [_falha(lista, exc)]
    lista.linhas.append(f"{len(conversas)} conversa(s) nao lida(s)")
    amostras, rotulo = conversas[:amostra], "nao lidas"
    if not conversas:
        lista.piorar("atencao")
        lista.linhas.append("sem conversa nao lida: vou olhar a estrutura em conversas ja lidas (so leitura)")
        try:
            amostras, rotulo = c.listar_conversas_nao_lidas(page_size=amostra, tipo="all"), "ja lidas"
        except Exception as exc:
            lista.linhas.append(f"nao consegui listar conversas lidas: {type(exc).__name__}: {mascarar(exc)}")
            amostras = []
    if amostras:
        campos = resumir_campos(amostras)
        lista.linhas.append(f"campos da conversa ({rotulo}):")
        lista.linhas += descrever_campos(campos, len(amostras))
        for aviso in conferir(campos, ESPERADO_SHOPEE_CONVERSA):
            lista.piorar("atencao")
            lista.linhas.append(f"ATENCAO: {aviso}")

    msgs = Passo("mensagens da conversa")
    todas: list[dict] = []
    for conv in amostras:
        try:
            mensagens = c.obter_mensagens_conversa(str(conv.get("conversation_id")))
        except Exception as exc:
            _falha(msgs, exc)
            continue
        todas += mensagens
        entrada = montar_entrada(loja, conv, mensagens)
        msgs.linhas.append(f"o robo montaria uma entrada desta conversa: {'sim' if entrada else 'nao'}"
                           + ("" if rotulo == "nao lidas" else " (conversa ja lida: 'nao' e normal)"))
    if todas:
        campos = resumir_campos(todas)
        msgs.linhas.append(f"campos das {len(todas)} mensagem(ns) lida(s):")
        msgs.linhas += descrever_campos(campos, len(todas))
        for aviso in conferir(campos, ESPERADO_SHOPEE_MENSAGEM):
            msgs.piorar("atencao")
            msgs.linhas.append(f"ATENCAO: {aviso}")
    elif msgs.estado == "ok":
        msgs.piorar("atencao")
        msgs.linhas.append("nenhuma mensagem para conferir a estrutura")
    return [lista, msgs]


# ---------------------------------------------------------------- ambiente e execucao

def verificar_ambiente(config: Config, env=None) -> list[Passo]:
    env = os.environ if env is None else env
    p = Passo("ambiente (so presente ou ausente, nenhum valor e mostrado)")
    for nome, obrigatoria in [("ANTHROPIC_API_KEY", True), ("SUPABASE_URL", True), ("SUPABASE_SERVICE_ROLE_KEY", True),
                              ("PAINEL_URL", False), ("ML_AGENT_USER_ID", False)]:
        ok = bool(env.get(nome))
        p.linhas.append(f"{nome}: {'definida' if ok else 'AUSENTE'}" + ("" if ok or obrigatoria else " (opcional)"))
        if not ok and obrigatoria:
            p.piorar("atencao")
    p.linhas.append(f"SHOPEE_ATIVO={'1' if config.shopee_ativo else '0'}  ML_ATIVO={'1' if config.ml_ativo else '0'} "
                    "(o teste ignora estes interruptores e olha todas as contas listadas)")
    return [p]


def executar(config: Config, canal: str = "todos", conta: str | None = None, amostra: int = 1,
             fabrica_ml=None, fabrica_shopee=None, env=None) -> list[tuple[str, list[Passo]]]:
    from atendimento.canais import hub

    fabrica_ml = fabrica_ml or hub._fabrica_ml
    fabrica_shopee = fabrica_shopee or hub._fabrica_shopee
    secoes: list[tuple[str, list[Passo]]] = [("Ambiente", verificar_ambiente(config, env))]
    if canal in ("todos", "shopee"):
        for loja in config.shopee_lojas:
            if conta and conta != loja:
                continue
            secoes.append((f"Shopee - {loja}", _proteger(lambda loja=loja: testar_shopee(
                loja, fabrica_shopee(loja, config.shopee_ambiente), amostra))))
    if canal in ("todos", "ml"):
        for nome in config.ml_contas:
            if conta and conta != nome:
                continue
            secoes.append((f"Mercado Livre - {nome}", _proteger(lambda nome=nome: testar_ml(
                nome, fabrica_ml(nome), amostra, config.ml_agent_user_id))))
    return secoes


def _proteger(fn) -> list[Passo]:
    """Uma conta com problema (sem credencial, sem token) nao pode derrubar o teste das outras."""
    try:
        return fn()
    except Exception as exc:
        return [_falha(Passo("credenciais"), exc)]


_ROTULO = {"ok": "[OK]      ", "atencao": "[ATENCAO] ", "falhou": "[FALHOU]  "}


def formatar(secoes: list[tuple[str, list[Passo]]]) -> str:
    out, contagem = [], {"ok": 0, "atencao": 0, "falhou": 0}
    for titulo, passos in secoes:
        out.append(f"\n== {titulo} ==")
        for p in passos:
            contagem[p.estado] += 1
            out.append(f"{_ROTULO[p.estado]}{p.nome}")
            out += [f"           {linha}" for linha in p.linhas]
    out.append(f"\nResumo: {contagem['ok']} ok, {contagem['atencao']} com atencao, {contagem['falhou']} falharam.")
    if contagem["falhou"]:
        out.append("Ha falhas: nao ligue os canais com falha em producao.")
    elif contagem["atencao"]:
        out.append("Sem falhas, mas ha pontos nao conferidos: leia os itens ATENCAO antes de ligar.")
    else:
        out.append("Tudo conferido.")
    return "\n".join(out)


def codigo_saida(secoes) -> int:
    return 1 if any(p.estado == "falhou" for _, ps in secoes for p in ps) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--canal", choices=["todos", "shopee", "ml"], default="todos")
    ap.add_argument("--conta", help="so esta conta (ex.: shopee_1 ou meli_conta_2)")
    ap.add_argument("--amostra", type=int, default=1, help="quantas conversas olhar por conta (1 a 5; padrao 1)")
    args = ap.parse_args(argv)

    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    secoes = executar(Config.do_ambiente(), args.canal, args.conta, max(1, min(args.amostra, 5)))
    print(formatar(secoes))
    return codigo_saida(secoes)


if __name__ == "__main__":
    sys.exit(main())
