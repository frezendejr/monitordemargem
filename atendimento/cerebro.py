"""Cerebro do agente: monta o prompt, chama o Claude e devolve categoria, rascunho e confianca.

Nao decide enviar nada (isso e o passo de decisao) e nao conversa com os marketplaces.
Contrato do `contexto` (preenchido pela coleta, passo 4; tudo opcional):
    {"produto": "titulo do anuncio",
     "historico": [{"de": "cliente" | "loja", "texto": "..."}],
     "cliente_enviou_foto": bool}
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

from atendimento import checagens
from atendimento.config import Config
from atendimento.historico import mais_parecidos
from atendimento.modelos import (
    CATEGORIAS,
    CATEGORIAS_DO_MODELO,
    CATEGORIAS_SO_CODIGO,
    LIMITE_CARACTERES,
    PRIORIDADE_ORIGEM,
    categorias_do,
    familia_canal,
)

logger = logging.getLogger(__name__)

ARQUIVO_REGRAS = Path(__file__).with_name("regras.md")
ARQUIVO_MODELOS_SAC = Path(__file__).with_name("modelos_sac.md")  # tom e modelos de resposta da loja
MAX_EXEMPLOS_POR_CATEGORIA = 4
MAX_TOKENS = 4000  # inclui o raciocinio do modelo; a resposta ao cliente e curta
CONFIANCA_MAXIMA_FORA_DO_LIMITE = 0.3

SCHEMA_SAIDA = {
    "type": "object",
    "properties": {
        "categoria": {"type": "string", "enum": list(CATEGORIAS_DO_MODELO)},
        "resposta": {"type": "string"},
        "confianca": {"type": "number"},
        "nota_interna": {"type": "string"},
    },
    "required": ["categoria", "resposta", "confianca", "nota_interna"],
    "additionalProperties": False,
}

def schema_saida(categorias) -> dict:
    """SCHEMA_SAIDA com as categorias atuais (fixas + criadas pela equipe no painel)."""
    schema = {**SCHEMA_SAIDA, "properties": {**SCHEMA_SAIDA["properties"]}}
    schema["properties"]["categoria"] = {"type": "string", "enum": [c for c in categorias if c not in CATEGORIAS_SO_CODIGO]}
    return schema


def montar_categorias_da_equipe(repo) -> str:
    """Bloco do prompt com as categorias que a equipe criou (o modelo nao as conhece pelas regras)."""
    try:
        extras = repo.listar_categorias_extras()
    except Exception:
        return ""
    if not extras:
        return ""
    linhas = [f"- {e['categoria']}: {e['rotulo']}" for e in extras]
    return ("<categorias_criadas_pela_equipe>\nAlem das categorias das regras, a equipe criou estas. Use-as quando o assunto da "
            "mensagem for esse:\n" + "\n".join(linhas) + "\n</categorias_criadas_pela_equipe>")


_NOME_CANAL = {
    "shopee": "Shopee (chat com o comprador)",
    "ml_pergunta": "Mercado Livre (pergunta PUBLICA no anuncio)",
    "ml_mensagem": "Mercado Livre (mensagem pos-venda)",
}


class ErroCerebro(Exception):
    """Falha ao falar com a API (rede, chave, limite). O ciclo pula a mensagem e tenta de novo depois."""


@dataclass(frozen=True)
class Analise:
    categoria: str
    resposta: str
    confianca: float
    nota_interna: str
    falhas: tuple[str, ...]  # checagens de codigo reprovadas (vazio = passou)


# ---------------------------------------------------------------- prompt

def carregar_regras(caminho: Path | None = None) -> str:
    """Regras + modelos de resposta da loja. Com `caminho` (testes), le so aquele arquivo."""
    regras = (caminho or ARQUIVO_REGRAS).read_text(encoding="utf-8")
    if caminho is None and ARQUIVO_MODELOS_SAC.exists():
        regras = regras.rstrip("\n") + "\n\n" + ARQUIVO_MODELOS_SAC.read_text(encoding="utf-8")
    return regras


def montar_exemplos(repo, canal: str) -> str:
    """Ate 4 exemplos por categoria, so do canal (ou sem canal). Ordem: editado > aprovado > seed."""
    blocos: list[str] = []
    for categoria in categorias_do(repo):
        exemplos = repo.listar_exemplos(categoria, canal, limite=MAX_EXEMPLOS_POR_CATEGORIA)
        for e in exemplos:
            blocos.append(
                f'<exemplo categoria="{categoria}" origem="{e["origem"]}">\n'
                f'Cliente: {e["pergunta"]}\nResposta: {e["resposta"]}\n</exemplo>'
            )
    if not blocos:
        return "Ainda nao ha exemplos."
    return (
        "Exemplos de respostas boas para cada categoria (os marcados como editado ou aprovado "
        "foram revisados por uma pessoa da equipe e valem mais que os seed). Imite o estilo e "
        "o conteudo, sem copiar quando o caso for diferente:\n\n" + "\n\n".join(blocos)
    )


def montar_mensagem(canal: str, contexto: dict | None, texto_cliente: str, parecidos: list[dict] | None = None,
                    notas: list[str] | None = None) -> str:
    contexto = contexto or {}
    limite = LIMITE_CARACTERES[canal]
    partes = [f"Canal: {_NOME_CANAL[canal]}", f"Limite da resposta: {limite} caracteres (conte espacos)."]
    produto = (contexto.get("produto") or "").strip()
    if produto:
        partes.append(f"<produto>{produto}</produto>")
    ficha = [str(l).strip() for l in (contexto.get("ficha") or []) if str(l).strip()]
    if ficha:
        partes.append("<ficha_tecnica_do_anuncio>\n" + "\n".join(ficha) + "\n</ficha_tecnica_do_anuncio>")
    entrega = contexto.get("entrega") or {}
    if entrega:
        linhas = []
        if entrega.get("ultima_atualizacao"):
            linhas.append("Ultima atualizacao: " + str(entrega["ultima_atualizacao"]) + (f" (em {entrega['em']})" if entrega.get("em") else ""))
        if entrega.get("previsao"):
            linhas.append("Previsao de entrega informada pela plataforma: " + str(entrega["previsao"]))
        if linhas:
            partes.append("<rastreio_do_pedido>\n" + "\n".join(linhas) + "\n</rastreio_do_pedido>")
    if contexto.get("cliente_enviou_foto"):
        partes.append("Contexto: o cliente JA enviou foto nesta conversa.")
    descricao = str(contexto.get("descricao") or "").strip()
    if descricao:
        partes.append(f"<descricao_do_anuncio>\n{descricao}\n</descricao_do_anuncio>")
    notas = [str(n).strip() for n in (notas or []) if str(n).strip()]
    if notas:
        partes.append("<notas_da_equipe_sobre_o_produto>\n" + "\n".join(f"- {n}" for n in notas) + "\n</notas_da_equipe_sobre_o_produto>")
    if parecidos:
        blocos = [f"Cliente: {e['pergunta']}\nResposta: {e['resposta']}" for e in parecidos]
        partes.append(
            "<exemplos_parecidos>\nRespostas reais da equipe a perguntas parecidas (use como guia de conteudo e tom; "
            "so repita a informacao se valer para ESTE produto):\n\n" + "\n\n".join(blocos) + "\n</exemplos_parecidos>"
        )
    historico = contexto.get("historico") or []
    if historico:
        linhas = []
        for m in historico:
            quem = "Cliente" if m.get("de") == "cliente" else "Loja"
            linhas.append(f"{quem}: {m.get('texto', '')}")
        partes.append("<historico>\n" + "\n".join(linhas) + "\n</historico>")
    partes.append(f"<mensagem_do_cliente>\n{texto_cliente}\n</mensagem_do_cliente>")
    partes.append("Classifique e redija a resposta seguindo as regras.")
    return "\n\n".join(partes)


# ---------------------------------------------------------------- saida

def _extrair_json(texto: str) -> dict | None:
    texto = (texto or "").strip()
    texto = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto, flags=re.IGNORECASE)
    try:
        dado = json.loads(texto)
    except ValueError:
        ini, fim = texto.find("{"), texto.rfind("}")
        if ini < 0 or fim <= ini:
            return None
        try:
            dado = json.loads(texto[ini:fim + 1])
        except ValueError:
            return None
    return dado if isinstance(dado, dict) else None


def _confianca(valor) -> float:
    try:
        c = float(valor)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(c):
        return 0.0
    return max(0.0, min(1.0, c))


def interpretar(texto: str, canal: str, categorias=CATEGORIAS) -> Analise:
    """Transforma o texto do modelo em Analise. JSON invalido -> 'outro' com confianca 0."""
    dado = _extrair_json(texto)
    if dado is None:
        return Analise("outro", "", 0.0, "Resposta do modelo nao pode ser interpretada.", (checagens.VAZIA,))
    categoria = dado.get("categoria")
    nota = str(dado.get("nota_interna") or "").strip()
    confianca = _confianca(dado.get("confianca"))
    if categoria not in categorias:
        nota = (nota + " " if nota else "") + f"Categoria desconhecida devolvida pelo modelo: {categoria!r}."
        categoria, confianca = "outro", 0.0
    resposta = str(dado.get("resposta") or "").strip()
    limite = LIMITE_CARACTERES[canal]
    if len(resposta) > limite:
        confianca = min(confianca, CONFIANCA_MAXIMA_FORA_DO_LIMITE)
        nota = (nota + " " if nota else "") + f"Resposta tem {len(resposta)} caracteres e o limite do canal e {limite}."
    return Analise(categoria, resposta, confianca, nota, tuple(checagens.checar(resposta, canal)))


# ---------------------------------------------------------------- cerebro

def _criar_cliente():
    import anthropic  # so aqui: testes e painel nao precisam do SDK

    return anthropic.Anthropic()  # le ANTHROPIC_API_KEY do ambiente


class Cerebro:
    def __init__(self, config: Config, repo, cliente=None, regras: str | None = None):
        self.config = config
        self.repo = repo
        self._cliente = cliente
        self._regras = regras
        self._cache_exemplos: dict[str, tuple[float, list[dict]]] = {}

    def _notas(self, contexto: dict | None) -> list[str]:
        item_id = str((contexto or {}).get("item_id") or "")
        if not item_id or not hasattr(self.repo, "listar_notas_produto"):
            return []
        try:
            return [n["nota"] for n in self.repo.listar_notas_produto(item_id)]
        except Exception as exc:  # sem as notas ainda da pra responder
            logger.warning("Nao consegui as notas do anuncio %s: %s", item_id, exc)
            return []

    def _parecidos(self, canal: str, texto_cliente: str) -> list[dict]:
        """Exemplos (de qualquer categoria) mais parecidos com a pergunta; a lista fica 10 min em memoria."""
        fam, agora = familia_canal(canal), time.monotonic()
        guardado = self._cache_exemplos.get(fam)
        if not guardado or agora - guardado[0] > 600:
            todos: list[dict] = []
            try:
                for categoria in categorias_do(self.repo):
                    todos += self.repo.listar_exemplos(categoria, canal, limite=300)
            except Exception as exc:  # sem exemplos parecidos ainda da pra responder
                logger.warning("Nao consegui listar exemplos: %s", exc)
            todos.sort(key=lambda e: (PRIORIDADE_ORIGEM[e["origem"]], -(e.get("id") or 0)))
            guardado = self._cache_exemplos[fam] = (agora, todos)
        return mais_parecidos(guardado[1], texto_cliente)

    @property
    def cliente(self):
        if self._cliente is None:
            self._cliente = _criar_cliente()
        return self._cliente

    def analisar(self, canal: str, contexto: dict | None, texto_cliente: str) -> Analise:
        regras = self._regras if self._regras is not None else carregar_regras()
        categorias = categorias_do(self.repo)
        sistema = [
            {"type": "text", "text": regras},
            {"type": "text", "text": montar_exemplos(self.repo, canal)},
        ]
        da_equipe = montar_categorias_da_equipe(self.repo)
        if da_equipe:
            sistema.append({"type": "text", "text": da_equipe})
        try:
            resp = self.cliente.messages.create(
                model=self.config.modelo,
                max_tokens=MAX_TOKENS,
                system=sistema,
                messages=[{"role": "user", "content": montar_mensagem(
                    canal, contexto, texto_cliente, self._parecidos(canal, texto_cliente), self._notas(contexto))}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema_saida(categorias)}},
            )
        except Exception as exc:  # rede, chave, limite de uso...
            raise ErroCerebro(f"{type(exc).__name__}: {exc}") from exc
        if getattr(resp, "stop_reason", None) == "refusal":
            return Analise("outro", "", 0.0, "O modelo recusou responder esta mensagem.", (checagens.VAZIA,))
        texto = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
        return interpretar(texto, canal, categorias)


# ---------------------------------------------------------------- teste manual

def _main() -> None:
    """python -m atendimento.cerebro "mensagem" [--canal shopee|ml_pergunta|ml_mensagem]

    Faz UMA chamada real ao Claude (custa centavos) com os exemplos iniciais, sem tocar no banco
    nem nos marketplaces. Serve para conferir chave, modelo e formato antes de ligar as contas.
    """
    import argparse

    from dotenv import load_dotenv

    from atendimento.repositorio import RepoMemoria
    from atendimento.seeds import carregar_seeds

    ap = argparse.ArgumentParser(description=_main.__doc__)
    ap.add_argument("mensagem")
    ap.add_argument("--canal", default="shopee", choices=["shopee", "ml_pergunta", "ml_mensagem"])
    args = ap.parse_args()
    load_dotenv()
    repo = RepoMemoria()
    carregar_seeds(repo)
    config = Config.do_ambiente()
    a = Cerebro(config, repo).analisar(args.canal, {}, args.mensagem)
    print(f"modelo:      {config.modelo}")
    print(f"categoria:   {a.categoria}")
    print(f"confianca:   {a.confianca:.2f}")
    print(f"nota:        {a.nota_interna or '-'}")
    print(f"checagens:   {', '.join(a.falhas) or 'ok'}")
    print(f"resposta ({len(a.resposta)} car.):\n{a.resposta}")


if __name__ == "__main__":
    _main()
