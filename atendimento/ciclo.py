"""Um ciclo do agente: promove categorias, envia o que a equipe aprovou, coleta mensagens novas,
analisa com o Claude, decide (enviar sozinho ou fila) e avisa a equipe."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Protocol

from atendimento import sem_conteudo
from atendimento.canais.base import ErroEnvio
from atendimento.cerebro import ErroCerebro
from atendimento.config import Config
from atendimento.decisao import decidir
from atendimento.modelos import CATEGORIA_NUNCA_AUTO, familia_canal
from atendimento.notificacao import SemDestinatario
from atendimento.prazo import vencida
from atendimento.promocao import avaliar_promocoes
from atendimento.repositorio import agora_iso

logger = logging.getLogger(__name__)


class Notificador(Protocol):
    def avisar(self, pendentes: list[dict]) -> None:
        """Avisa a equipe (so quantidade e link; nunca dado do cliente). Levanta se nao conseguiu."""


@dataclass
class Resumo:
    promovidas: list[str] = field(default_factory=list)
    aprovadas_enviadas: int = 0
    erros_envio: int = 0          # aprovadas ou automaticas que a API recusou
    coletadas: int = 0
    novas: int = 0
    enviadas_auto: int = 0
    para_revisar: int = 0
    falhas_cerebro: int = 0
    adiadas: int = 0              # alem do limite do ciclo; ficam para o proximo
    avisadas: int = 0
    removidas: int = 0            # saiu da fila (prazo vencido ou ja respondida no marketplace)
    erros_coleta: list[str] = field(default_factory=list)

    def linha(self) -> str:
        return (f"coletadas={self.coletadas} novas={self.novas} auto={self.enviadas_auto} "
                f"revisar={self.para_revisar} aprovadas_enviadas={self.aprovadas_enviadas} "
                f"erros_envio={self.erros_envio} falhas_claude={self.falhas_cerebro} adiadas={self.adiadas} "
                f"avisadas={self.avisadas} removidas={self.removidas} promovidas={self.promovidas or '-'} erros_coleta={len(self.erros_coleta)}")


def _canal_ligado(config: Config, canal: str) -> bool:
    return config.shopee_ativo if familia_canal(canal) == "shopee" else config.ml_ativo


def registrar_exemplo(repo, msg: dict) -> None:
    """A resposta revisada vira exemplo para os proximos prompts: 'editado' se a pessoa mexeu no texto
    ou na categoria, senao 'aprovado'. 'outro' nao gera exemplo (nao tem padrao a imitar)."""
    categoria = msg.get("categoria") or msg.get("categoria_sugerida")
    if not categoria or categoria == CATEGORIA_NUNCA_AUTO or not msg.get("resposta_final"):
        return
    repo.inserir_exemplo(
        categoria, familia_canal(msg["canal"]), msg["texto_cliente"], msg["resposta_final"],
        "editado" if msg.get("editada") else "aprovado",
    )


def enviar_aprovadas(repo, canais, config: Config, resumo: Resumo) -> None:
    """Envia o que a equipe aprovou no painel. Canal desligado: deixa como esta (nao vira erro)."""
    for msg in repo.listar_mensagens("aprovada"):
        if not _canal_ligado(config, msg["canal"]):
            continue
        try:
            canais.enviar(msg, msg.get("resposta_final") or "")
        except ErroEnvio as exc:
            repo.atualizar_mensagem(msg["id"], status="erro", erro=str(exc))
            resumo.erros_envio += 1
            logger.warning("Envio da mensagem %s falhou: %s", msg["id"], exc)
            continue
        try:
            repo.atualizar_mensagem(msg["id"], status="enviada", erro=None, resolvido_em=agora_iso())
        except Exception:
            # O cliente JA recebeu. Se ficar 'aprovada', o proximo ciclo reenviaria em duplicidade.
            logger.critical("Mensagem %s ENVIADA mas nao consegui gravar o status - conferir no banco", msg["id"])
            raise
        resumo.aprovadas_enviadas += 1
        try:
            registrar_exemplo(repo, msg)
        except Exception:
            logger.exception("Mensagem %s enviada, mas nao consegui salvar como exemplo", msg["id"])


def _processar_entrada(entrada, repo, canais, cerebro, config: Config, modos: dict, resumo: Resumo) -> None:
    analise = sem_conteudo.analisar(entrada.canal, entrada.contexto, entrada.texto_cliente) or cerebro.analisar(
        entrada.canal, entrada.contexto, entrada.texto_cliente)
    decisao = decidir(analise, modos.get(analise.categoria, "revisar"), config)
    registro = entrada.como_registro()
    registro["contexto"] = {**entrada.contexto, "agente": {"motivos": list(decisao.motivos), "checagens": list(analise.falhas)}}
    registro.update(
        categoria=analise.categoria, categoria_sugerida=analise.categoria, confianca=analise.confianca,
        rascunho=analise.resposta, nota_interna=analise.nota_interna or None, status="pendente",
    )
    id_ = repo.inserir_mensagem(registro)
    if id_ is None:  # outra execucao gravou a mesma mensagem no meio tempo
        return
    resumo.novas += 1
    if not decisao.enviar_sozinho:
        resumo.para_revisar += 1
        return
    try:
        canais.enviar({**registro, "id": id_}, analise.resposta)
    except ErroEnvio as exc:
        repo.atualizar_mensagem(id_, status="erro", erro=str(exc))
        resumo.erros_envio += 1
        logger.warning("Envio automatico da mensagem %s falhou: %s", id_, exc)
        return
    try:
        repo.atualizar_mensagem(id_, status="enviada_auto", resposta_final=analise.resposta, resolvido_em=agora_iso())
    except Exception:
        logger.critical("Mensagem %s ENVIADA automaticamente mas nao consegui gravar o status - conferir no banco", id_)
        raise
    resumo.enviadas_auto += 1


_INTERVALO_LOG_AVISO_S = 30 * 60
_ultimo_log_aviso: dict[str, float] = {}


def _avisar_no_log(texto: str) -> None:
    """Falha de aviso e problema de configuracao, nao de cliente: uma linha, no maximo a cada 30 min por motivo
    (a falha se repete todo ciclo ate alguem corrigir; sem isso o log vira so isso)."""
    agora = time.monotonic()
    if agora - _ultimo_log_aviso.get(texto, -_INTERVALO_LOG_AVISO_S) >= _INTERVALO_LOG_AVISO_S:
        _ultimo_log_aviso[texto] = agora
        logger.warning(texto)


def avisar_equipe(repo, notificador: Notificador | None, resumo: Resumo) -> None:
    if notificador is None:
        return
    pendentes = [m for st in ("pendente", "erro") for m in repo.listar_mensagens(st) if not m.get("notificada_em")]
    if not pendentes:
        return
    try:
        notificador.avisar(pendentes)
    except SemDestinatario as exc:
        _avisar_no_log(f"Equipe nao avisada: {exc}")
        return
    except Exception as exc:
        _avisar_no_log(f"Nao consegui avisar a equipe (tento de novo no proximo ciclo): {exc}")
        return
    agora = agora_iso()
    for m in pendentes:
        repo.atualizar_mensagem(m["id"], notificada_em=agora)
    resumo.avisadas = len(pendentes)


def limpar_fila(repo, config: Config, coleta) -> int:
    """Tira da fila o que nao precisa mais de resposta da equipe. Devolve quantas saiu.
    1) passou do prazo de resposta; 2) pergunta publica do ML que ja nao esta sem resposta (foi respondida
    ou apagada no proprio ML; so vale a conta cuja coleta funcionou neste ciclo); 3) o cliente escreveu de novo
    na mesma conversa: so a mensagem mais nova fica (ela ja traz as anteriores)."""
    abertas = {(e.conta, e.ref_externa) for e in coleta.entradas if e.canal == "ml_pergunta"}
    contas_com_erro = " ".join(coleta.erros)
    removidas = 0
    recentes = repo.listar_mensagens(None, limite=1000, recentes=True)
    mais_nova: dict[tuple, int] = {}
    for m in recentes:
        if m["canal"] != "ml_pergunta":  # cada pergunta publica e uma conversa propria
            chave = (m["canal"], m["conta"], m["ref_externa"])
            mais_nova[chave] = max(mais_nova.get(chave, 0), m["id"])
    for m in recentes:
        if m["status"] not in ("pendente", "erro"):
            continue
        recebida = (m.get("contexto") or {}).get("recebida_em")
        motivo = None
        if vencida(recebida, config.prazo_resposta_horas):
            motivo = "prazo_vencido"
        elif m["canal"] != "ml_pergunta" and mais_nova[(m["canal"], m["conta"], m["ref_externa"])] > m["id"]:
            motivo = "substituida_por_mensagem_mais_nova"  # o cliente escreveu de novo: a mais nova ja traz tudo
        elif m["canal"] == "ml_pergunta" and f"ML {m['conta']}:" not in contas_com_erro \
                and (m["conta"], m["ref_externa"]) not in abertas:
            motivo = "resolvida_no_marketplace"
        if motivo is None:
            continue
        contexto = dict(m.get("contexto") or {})
        contexto["agente"] = {**(contexto.get("agente") or {}), "descartado_por": f"({motivo})"}
        repo.atualizar_mensagem(m["id"], status="descartada", resolvido_em=agora_iso(), contexto=contexto)
        removidas += 1
    return removidas


CAMPOS_VISUAIS = ("foto", "produto", "link", "item_id", "entrega", "ficha", "descricao")


def completar_contexto_das_abertas(repo, entradas) -> int:
    """Mensagem que ja esta na fila e ainda nao tem foto/produto/rastreio (guardada antes de o robo coletar isso)
    recebe o que a coleta de agora trouxe. So acrescenta campos que faltam; nunca troca o que ja existe."""
    abertas = {(m["canal"], m["conta"], m["ref_externa"], m["ultima_msg_id"]): m
               for m in repo.listar_mensagens(["pendente", "erro"], limite=1000)}
    atualizadas = 0
    for e in entradas:
        m = abertas.get((e.canal, e.conta, e.ref_externa, e.ultima_msg_id))
        if not m:
            continue
        contexto = dict(m.get("contexto") or {})
        novos = {k: e.contexto[k] for k in CAMPOS_VISUAIS if e.contexto.get(k) and not contexto.get(k)}
        if novos:
            repo.atualizar_mensagem(m["id"], contexto={**contexto, **novos})
            atualizadas += 1
    return atualizadas


def executar_ciclo(config: Config, repo, canais, cerebro, notificador: Notificador | None = None) -> Resumo:
    resumo = Resumo()
    resumo.promovidas = avaliar_promocoes(repo, config)
    enviar_aprovadas(repo, canais, config, resumo)

    coleta = canais.coletar()
    resumo.erros_coleta = coleta.erros
    resumo.coletadas = len(coleta.entradas)
    resumo.removidas = limpar_fila(repo, config, coleta)
    try:
        completar_contexto_das_abertas(repo, coleta.entradas)
    except Exception as exc:  # e um extra: nao pode parar o ciclo
        logger.warning("Nao consegui completar o contexto das mensagens abertas: %s", exc)
    modos = repo.obter_modos()
    analisadas = 0
    for i, entrada in enumerate(coleta.entradas):
        if repo.mensagem_existe(entrada.canal, entrada.conta, entrada.ultima_msg_id):
            continue  # ja vista: nunca reprocessa (nem gasta chamada ao Claude)
        if vencida(entrada.contexto.get("recebida_em"), config.prazo_resposta_horas):
            continue  # passou do prazo de resposta: nao entra na fila nem gasta chamada ao Claude
        if analisadas >= config.max_por_ciclo:
            resumo.adiadas = sum(
                1 for e in coleta.entradas[i:] if not repo.mensagem_existe(e.canal, e.conta, e.ultima_msg_id)
            )
            break
        analisadas += 1
        try:
            _processar_entrada(entrada, repo, canais, cerebro, config, modos, resumo)
        except ErroCerebro as exc:
            resumo.falhas_cerebro += 1  # nao grava nada: a mensagem volta na proxima coleta
            logger.warning("Claude indisponivel para %s/%s: %s", entrada.canal, entrada.ultima_msg_id, exc)

    avisar_equipe(repo, notificador, resumo)
    return resumo
