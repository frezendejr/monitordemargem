"""Persistencia do agente. `RepoSupabase` e o de producao (PostgREST com a chave
service role, mesmo padrao de supabase_writer.py); `RepoMemoria` tem a mesma
interface e e usado nos testes (sem rede).

Chave de dedupe de mensagens: (canal, conta, ultima_msg_id) - a mesma
mensagem do cliente nunca vira dois registros.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Protocol

import requests

from atendimento.modelos import (
    juntar_categorias,
    CATEGORIA_NUNCA_AUTO,
    CATEGORIAS,
    MODO_INICIAL,
    MODOS,
    ORIGENS_EXEMPLO,
    PRIORIDADE_ORIGEM,
    STATUS,
    familia_canal,
)


def agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Repositorio(Protocol):
    def inserir_mensagem(self, dados: dict) -> int | None: ...
    def mensagem_existe(self, canal: str, conta: str, ultima_msg_id: str) -> bool: ...
    def obter_mensagem(self, id_: int) -> dict | None: ...
    def listar_mensagens(self, status: str | list[str] | None = None, limite: int = 100, recentes: bool = False) -> list[dict]: ...
    def atualizar_mensagem(self, id_: int, **campos) -> None: ...
    def remover_mensagem_aberta(self, id_: int) -> None: ...
    def resumo_mensagens(self, desde=None) -> list[dict]: ...
    def contar_abertas(self) -> int: ...
    def obter_saude(self) -> list[dict]: ...
    def salvar_saude(self, registro: dict) -> None: ...
    def listar_notas_produto(self, item_id: str) -> list[dict]: ...
    def salvar_nota_produto(self, item_id: str, nota: str, autor: str) -> None: ...
    def listar_exemplos(self, categoria: str, canal: str, limite: int = 4) -> list[dict]: ...
    def inserir_exemplo(self, categoria: str, canal: str | None, pergunta: str, resposta: str, origem: str) -> None: ...
    def contar_exemplos(self, origem: str | None = None) -> int: ...
    def obter_modos(self) -> dict[str, str]: ...
    def categorias(self) -> tuple[str, ...]: ...
    def listar_categorias_extras(self) -> list[dict]: ...
    def criar_categoria_extra(self, categoria: str, rotulo: str, autor: str) -> None: ...
    def definir_modo(self, categoria: str, modo: str) -> None: ...
    def contagens_treino(self) -> dict[str, dict[str, int]]: ...
    def obter_usuario(self, usuario: str) -> dict | None: ...
    def listar_usuarios(self, so_ativos: bool = True) -> list[dict]: ...
    def salvar_usuario(self, usuario: str, nome: str, senha_hash: str, telefone: str | None, avisar: bool = True,
                       **acessos) -> None: ...
    def atualizar_usuario(self, usuario: str, **campos) -> None: ...
    def desativar_usuario(self, usuario: str) -> None: ...


def _validar_modo(categoria: str, modo: str, validas=CATEGORIAS) -> None:
    if categoria not in validas:
        raise ValueError(f"Categoria desconhecida: {categoria}")
    if modo not in MODOS:
        raise ValueError(f"Modo invalido: {modo}")
    if categoria == CATEGORIA_NUNCA_AUTO and modo != "revisar":
        raise ValueError('A categoria "outro" sempre revisa e nunca pode ser promovida')


_CAMPOS_RESUMO = ("status", "canal", "categoria", "criado_em", "resolvido_em")
CAMPOS_ACESSO = ("acesso_atendimento", "acesso_monitor", "admin", "trocar_senha")
CAMPOS_EDITAVEIS = CAMPOS_ACESSO + ("ativo", "nome", "telefone", "avisar", "senha_hash")


def _validar_campos_usuario(campos: dict, permitidos: tuple[str, ...]) -> None:
    extras = set(campos) - set(permitidos)
    if extras:
        raise ValueError(f"Campo de usuario invalido: {', '.join(sorted(extras))}")


def _validar_status(status: str) -> None:
    if status not in STATUS:
        raise ValueError(f"Status invalido: {status}")


def _validar_exemplo(categoria: str, canal: str | None, origem: str, validas=CATEGORIAS) -> None:
    if categoria not in validas:
        raise ValueError(f"Categoria desconhecida: {categoria}")
    if canal not in (None, "shopee", "ml"):
        raise ValueError(f"Canal de exemplo invalido: {canal}")
    if origem not in ORIGENS_EXEMPLO:
        raise ValueError(f"Origem invalida: {origem}")


def _contagens(mensagens: list[dict]) -> dict[str, dict[str, int]]:
    """Revisoes = respostas enviadas pelo painel (status 'enviada'), agrupadas pela
    categoria que o Claude SUGERIU (se o humano corrigiu a categoria, conta como
    edicao daquela categoria). Sem edicao = editada falso."""
    out: dict[str, dict[str, int]] = {}
    for m in mensagens:
        if m.get("status") != "enviada":
            continue
        cat = m.get("categoria_sugerida") or m.get("categoria")
        if not cat:
            continue
        c = out.setdefault(cat, {"revisoes": 0, "sem_edicao": 0})
        c["revisoes"] += 1
        if not m.get("editada"):
            c["sem_edicao"] += 1
    return out


class RepoMemoria:
    """Mesma interface do RepoSupabase, em memoria (testes)."""

    def __init__(self) -> None:
        self.mensagens: dict[int, dict] = {}
        self.exemplos: list[dict] = []
        self.modos: dict[str, str] = {}
        self.usuarios: dict[str, dict] = {}
        self._seq_msg = 0
        self._seq_ex = 0

    # --- mensagens
    def inserir_mensagem(self, dados: dict) -> int | None:
        if self.mensagem_existe(dados["canal"], dados["conta"], dados["ultima_msg_id"]):
            return None
        _validar_status(dados.get("status", "pendente"))
        self._seq_msg += 1
        reg = {
            "id": self._seq_msg, "status": "pendente", "editada": False, "erro": None,
            "resposta_final": None, "resolvido_em": None, "notificada_em": None,
            "criado_em": agora_iso(), **dados,
        }
        self.mensagens[self._seq_msg] = reg
        return self._seq_msg

    def mensagem_existe(self, canal: str, conta: str, ultima_msg_id: str) -> bool:
        return any(
            m["canal"] == canal and m["conta"] == conta and m["ultima_msg_id"] == ultima_msg_id
            for m in self.mensagens.values()
        )

    def obter_mensagem(self, id_: int) -> dict | None:
        m = self.mensagens.get(id_)
        return dict(m) if m else None

    def listar_mensagens(self, status: str | list[str] | None = None, limite: int = 100, recentes: bool = False) -> list[dict]:
        """Mais antigas primeiro; com recentes=True, as mais novas primeiro (historico)."""
        aceitos = None if status is None else ([status] if isinstance(status, str) else list(status))
        itens = [m for m in self.mensagens.values() if aceitos is None or m["status"] in aceitos]
        itens.sort(key=lambda m: m["id"], reverse=recentes)
        return [dict(m) for m in itens[:limite]]

    def resumo_mensagens(self, desde=None) -> list[dict]:
        """status/canal/categoria/datas das mensagens criadas a partir de `desde` (datetime UTC), sem os textos."""
        from atendimento.metricas import quando

        return [{k: m.get(k) for k in _CAMPOS_RESUMO} for m in self.mensagens.values()
                if desde is None or ((quando(m.get("criado_em")) or desde) >= desde)]

    def contar_abertas(self) -> int:
        return sum(1 for m in self.mensagens.values() if m["status"] in ("pendente", "erro", "aprovada"))

    def obter_saude(self) -> list[dict]:
        return [dict(r) for r in getattr(self, "saude", {}).values()]

    def salvar_saude(self, registro: dict) -> None:
        if not hasattr(self, "saude"):
            self.saude = {}
        self.saude[(registro["marketplace"], registro["conta"])] = dict(registro)

    def remover_mensagem_aberta(self, id_: int) -> None:
        m = self.mensagens.get(id_)
        if m is None or m["status"] not in ("pendente", "erro"):
            raise KeyError(id_)
        del self.mensagens[id_]

    def listar_notas_produto(self, item_id: str) -> list[dict]:
        return [dict(n) for n in getattr(self, "notas", []) if n["item_id"] == item_id]

    def salvar_nota_produto(self, item_id: str, nota: str, autor: str) -> None:
        if not hasattr(self, "notas"):
            self.notas = []
        self.notas.append({"id": len(self.notas) + 1, "item_id": item_id, "nota": nota, "criado_por": autor, "criado_em": agora_iso()})

    def atualizar_mensagem(self, id_: int, **campos) -> None:
        if "status" in campos:
            _validar_status(campos["status"])
        self.mensagens[id_].update(campos)

    # --- exemplos
    def listar_exemplos(self, categoria: str, canal: str, limite: int = 4) -> list[dict]:
        fam = familia_canal(canal)
        itens = [e for e in self.exemplos if e["categoria"] == categoria and e["canal"] in (None, fam)]
        itens.sort(key=lambda e: (PRIORIDADE_ORIGEM[e["origem"]], -e["id"]))
        return [dict(e) for e in itens[:limite]]

    def inserir_exemplo(self, categoria: str, canal: str | None, pergunta: str, resposta: str, origem: str) -> None:
        _validar_exemplo(categoria, canal, origem, self._validas(categoria))
        self._seq_ex += 1
        self.exemplos.append({
            "id": self._seq_ex, "categoria": categoria, "canal": canal, "pergunta": pergunta,
            "resposta": resposta, "origem": origem, "criado_em": agora_iso(),
        })

    def contar_exemplos(self, origem: str | None = None) -> int:
        return sum(1 for e in self.exemplos if origem is None or e["origem"] == origem)

    def _validas(self, categoria: str) -> tuple[str, ...]:
        """Categorias aceitas; so consulta as criadas pela equipe quando a categoria nao e uma das fixas."""
        return CATEGORIAS if categoria in CATEGORIAS else self.categorias()

    # --- categorias criadas pela equipe
    def listar_categorias_extras(self) -> list[dict]:
        return [dict(c) for c in getattr(self, "extras", [])]

    def criar_categoria_extra(self, categoria: str, rotulo: str, autor: str) -> None:
        if not hasattr(self, "extras"):
            self.extras = []
        if any(c["categoria"] == categoria for c in self.extras):
            raise ValueError("Esse assunto ja existe")
        self.extras.append({"categoria": categoria, "rotulo": rotulo, "criado_por": autor, "criado_em": agora_iso()})

    def categorias(self) -> tuple[str, ...]:
        return juntar_categorias(c["categoria"] for c in self.listar_categorias_extras())

    # --- modos
    def obter_modos(self) -> dict[str, str]:
        return {c: self.modos.get(c, MODO_INICIAL.get(c, "revisar")) for c in self.categorias()}

    def definir_modo(self, categoria: str, modo: str) -> None:
        _validar_modo(categoria, modo, self._validas(categoria))
        self.modos[categoria] = modo

    def contagens_treino(self) -> dict[str, dict[str, int]]:
        return _contagens(list(self.mensagens.values()))

    # --- usuarios do painel
    def obter_usuario(self, usuario: str) -> dict | None:
        u = self.usuarios.get(usuario)
        return dict(u) if u else None

    def listar_usuarios(self, so_ativos: bool = True) -> list[dict]:
        return [dict(u) for u in self.usuarios.values() if u["ativo"] or not so_ativos]

    def salvar_usuario(self, usuario: str, nome: str, senha_hash: str, telefone: str | None, avisar: bool = True,
                       **acessos) -> None:
        _validar_campos_usuario(acessos, CAMPOS_ACESSO)
        antigo = self.usuarios.get(usuario, {})
        self.usuarios[usuario] = {
            **antigo, "usuario": usuario, "nome": nome, "senha_hash": senha_hash,
            "telefone": telefone, "avisar": avisar, "ativo": True,
            **{k: v for k, v in acessos.items() if v is not None},
        }

    def atualizar_usuario(self, usuario: str, **campos) -> None:
        _validar_campos_usuario(campos, CAMPOS_EDITAVEIS)
        if usuario not in self.usuarios:
            raise KeyError(usuario)
        self.usuarios[usuario].update(campos)

    def desativar_usuario(self, usuario: str) -> None:
        if usuario not in self.usuarios:
            raise KeyError(usuario)
        self.usuarios[usuario]["ativo"] = False


class RepoSupabase:
    """PostgREST com a chave service role (as tabelas nao tem policy anon)."""

    def __init__(self, url: str | None = None, key: str | None = None, sessao=None) -> None:
        self.url = (url or os.environ["SUPABASE_URL"]).rstrip("/")
        self.key = key or os.environ["SUPABASE_SERVICE_ROLE_KEY"]
        self.http = sessao or requests

    def _h(self, prefer: str | None = None) -> dict:
        h = {"apikey": self.key, "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        if prefer:
            h["Prefer"] = prefer
        return h

    def _get(self, tabela: str, params: dict) -> list[dict]:
        r = self.http.get(f"{self.url}/rest/v1/{tabela}", params=params, headers=self._h(), timeout=20)
        r.raise_for_status()
        return r.json()

    # --- mensagens
    def inserir_mensagem(self, dados: dict) -> int | None:
        _validar_status(dados.get("status", "pendente"))
        r = self.http.post(
            f"{self.url}/rest/v1/atendimento_mensagens?on_conflict=canal,conta,ultima_msg_id",
            json=dados,
            headers=self._h("resolution=ignore-duplicates,return=representation"),
            timeout=20,
        )
        r.raise_for_status()
        linhas = r.json()
        return linhas[0]["id"] if linhas else None  # lista vazia = duplicada

    def mensagem_existe(self, canal: str, conta: str, ultima_msg_id: str) -> bool:
        linhas = self._get("atendimento_mensagens", {
            "select": "id", "canal": f"eq.{canal}", "conta": f"eq.{conta}",
            "ultima_msg_id": f"eq.{ultima_msg_id}", "limit": 1,
        })
        return bool(linhas)

    def obter_mensagem(self, id_: int) -> dict | None:
        linhas = self._get("atendimento_mensagens", {"select": "*", "id": f"eq.{id_}"})
        return linhas[0] if linhas else None

    def listar_mensagens(self, status: str | list[str] | None = None, limite: int = 100, recentes: bool = False) -> list[dict]:
        params = {"select": "*", "order": "id.desc" if recentes else "id.asc", "limit": limite}
        if isinstance(status, str):
            params["status"] = f"eq.{status}"
        elif status:
            params["status"] = f"in.({','.join(status)})"
        return self._get("atendimento_mensagens", params)

    def resumo_mensagens(self, desde=None) -> list[dict]:
        base = {"select": ",".join(_CAMPOS_RESUMO), "order": "id.asc"}
        if desde is not None:
            base["criado_em"] = "gte." + desde.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        linhas: list[dict] = []
        for offset in range(0, 100_000, 1000):  # o Supabase devolve no maximo 1000 por vez
            bloco = self._get("atendimento_mensagens", {**base, "limit": 1000, "offset": offset})
            linhas += bloco
            if len(bloco) < 1000:
                break
        return linhas

    def contar_abertas(self) -> int:
        return len(self._get("atendimento_mensagens", {"select": "id", "status": "in.(pendente,erro,aprovada)", "limit": 10000}))

    def obter_saude(self) -> list[dict]:
        return self._get("margin_monitor_saude_contas", {"select": "*", "limit": 100})

    def salvar_saude(self, registro: dict) -> None:
        r = self.http.post(
            f"{self.url}/rest/v1/margin_monitor_saude_contas?on_conflict=marketplace,conta",
            json=registro, headers=self._h("resolution=merge-duplicates"), timeout=20,
        )
        r.raise_for_status()

    def remover_mensagem_aberta(self, id_: int) -> None:
        """Apaga uma mensagem ainda nao resolvida (o robo a recoleta e refaz o rascunho). KeyError se nao existir ou ja resolvida."""
        r = self.http.delete(
            f"{self.url}/rest/v1/atendimento_mensagens", params={"id": f"eq.{id_}", "status": "in.(pendente,erro)"},
            headers=self._h("return=representation"), timeout=20,
        )
        r.raise_for_status()
        if not r.json():
            raise KeyError(id_)

    def listar_notas_produto(self, item_id: str) -> list[dict]:
        return self._get("atendimento_notas_produto", {"select": "*", "item_id": f"eq.{item_id}", "order": "id.asc", "limit": 50})

    def salvar_nota_produto(self, item_id: str, nota: str, autor: str) -> None:
        r = self.http.post(
            f"{self.url}/rest/v1/atendimento_notas_produto",
            json={"item_id": item_id, "nota": nota, "criado_por": autor}, headers=self._h(), timeout=20,
        )
        r.raise_for_status()

    def atualizar_mensagem(self, id_: int, **campos) -> None:
        if "status" in campos:
            _validar_status(campos["status"])
        r = self.http.patch(
            f"{self.url}/rest/v1/atendimento_mensagens?id=eq.{id_}", json=campos, headers=self._h(), timeout=20
        )
        r.raise_for_status()

    # --- exemplos
    def listar_exemplos(self, categoria: str, canal: str, limite: int = 4) -> list[dict]:
        fam = familia_canal(canal)
        linhas = self._get("atendimento_exemplos", {
            "select": "*", "categoria": f"eq.{categoria}", "or": f"(canal.is.null,canal.eq.{fam})",
            "order": "id.desc", "limit": 200,
        })
        linhas.sort(key=lambda e: (PRIORIDADE_ORIGEM[e["origem"]], -e["id"]))
        return linhas[:limite]

    def inserir_exemplo(self, categoria: str, canal: str | None, pergunta: str, resposta: str, origem: str) -> None:
        _validar_exemplo(categoria, canal, origem, self._validas(categoria))
        r = self.http.post(
            f"{self.url}/rest/v1/atendimento_exemplos",
            json={"categoria": categoria, "canal": canal, "pergunta": pergunta, "resposta": resposta, "origem": origem},
            headers=self._h(), timeout=20,
        )
        r.raise_for_status()

    def contar_exemplos(self, origem: str | None = None) -> int:
        params = {"select": "id"}
        if origem:
            params["origem"] = f"eq.{origem}"
        return len(self._get("atendimento_exemplos", params))

    def _validas(self, categoria: str) -> tuple[str, ...]:
        """Categorias aceitas; so consulta as criadas pela equipe quando a categoria nao e uma das fixas."""
        return CATEGORIAS if categoria in CATEGORIAS else self.categorias()

    # --- categorias criadas pela equipe (lista em cache por 60 s; sem a tabela, so as fixas)
    def listar_categorias_extras(self) -> list[dict]:
        agora = time.monotonic()
        guardado = getattr(self, "_cache_extras", None)
        if guardado and agora - guardado[0] < 60:
            return guardado[1]
        try:
            linhas = self._get("atendimento_categorias", {"select": "*", "order": "criado_em.asc", "limit": 200})
        except Exception:
            linhas = []
        self._cache_extras = (agora, linhas)
        return linhas

    def criar_categoria_extra(self, categoria: str, rotulo: str, autor: str) -> None:
        r = self.http.post(
            f"{self.url}/rest/v1/atendimento_categorias",
            json={"categoria": categoria, "rotulo": rotulo, "criado_por": autor}, headers=self._h(), timeout=20,
        )
        if r.status_code == 409:
            raise ValueError("Esse assunto ja existe")
        r.raise_for_status()
        self._cache_extras = None

    def categorias(self) -> tuple[str, ...]:
        return juntar_categorias(c["categoria"] for c in self.listar_categorias_extras())

    # --- modos
    def obter_modos(self) -> dict[str, str]:
        salvos = {l["categoria"]: l["modo"] for l in self._get("atendimento_modos", {"select": "categoria,modo"})}
        return {c: salvos.get(c, MODO_INICIAL.get(c, "revisar")) for c in self.categorias()}

    def definir_modo(self, categoria: str, modo: str) -> None:
        _validar_modo(categoria, modo, self._validas(categoria))
        r = self.http.post(
            f"{self.url}/rest/v1/atendimento_modos?on_conflict=categoria",
            json={"categoria": categoria, "modo": modo, "atualizado_em": agora_iso()},
            headers=self._h("resolution=merge-duplicates"), timeout=20,
        )
        r.raise_for_status()

    def contagens_treino(self) -> dict[str, dict[str, int]]:
        linhas = self._get("atendimento_mensagens", {
            "select": "status,categoria,categoria_sugerida,editada", "status": "eq.enviada", "limit": 10000,
        })
        return _contagens(linhas)

    # --- usuarios do painel
    def obter_usuario(self, usuario: str) -> dict | None:
        linhas = self._get("atendimento_usuarios", {"select": "*", "usuario": f"eq.{usuario}"})
        return linhas[0] if linhas else None

    def listar_usuarios(self, so_ativos: bool = True) -> list[dict]:
        params = {"select": "*"}
        if so_ativos:
            params["ativo"] = "eq.true"
        return self._get("atendimento_usuarios", params)

    def salvar_usuario(self, usuario: str, nome: str, senha_hash: str, telefone: str | None, avisar: bool = True,
                       **acessos) -> None:
        _validar_campos_usuario(acessos, CAMPOS_ACESSO)
        corpo = {"usuario": usuario, "nome": nome, "senha_hash": senha_hash, "telefone": telefone, "avisar": avisar,
                 "ativo": True, **{k: v for k, v in acessos.items() if v is not None}}
        r = self.http.post(
            f"{self.url}/rest/v1/atendimento_usuarios?on_conflict=usuario", json=corpo,
            headers=self._h("resolution=merge-duplicates"), timeout=20,
        )
        r.raise_for_status()

    def atualizar_usuario(self, usuario: str, **campos) -> None:
        _validar_campos_usuario(campos, CAMPOS_EDITAVEIS)
        r = self.http.patch(
            f"{self.url}/rest/v1/atendimento_usuarios", params={"usuario": f"eq.{usuario}"}, json=campos,
            headers=self._h("return=representation"), timeout=20,
        )
        r.raise_for_status()
        if not r.json():
            raise KeyError(usuario)

    def desativar_usuario(self, usuario: str) -> None:
        r = self.http.patch(
            f"{self.url}/rest/v1/atendimento_usuarios", params={"usuario": f"eq.{usuario}"}, json={"ativo": False},
            headers=self._h("return=representation"), timeout=20,
        )
        r.raise_for_status()
        if not r.json():
            raise KeyError(usuario)
