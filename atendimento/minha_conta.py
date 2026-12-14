"""Caixa 'Alterar minha senha', usada no monitor e no painel de atendimento (mesmos usuarios)."""

from __future__ import annotations

from atendimento import sessao
from atendimento.auth import ErroSenha, trocar_senha


def caixa_trocar_senha(st, repo, usuario: dict, segredo: str) -> None:
    with st.expander("🔑 Alterar minha senha"):
        aviso = st.session_state.get("senha_trocada_ok")  # fica na tela ate a proxima tentativa (o navegador faz mais de uma releitura)
        if aviso:
            st.success(aviso)
        with st.form("form_trocar_senha", clear_on_submit=True):
            atual = st.text_input("Senha atual", type="password")
            nova = st.text_input("Nova senha (mínimo 8 caracteres)", type="password")
            confirmacao = st.text_input("Repita a nova senha", type="password")
            enviar = st.form_submit_button("Salvar nova senha")
        if not enviar:
            return
        st.session_state.pop("senha_trocada_ok", None)
        try:
            trocar_senha(repo, usuario["usuario"], atual, nova, confirmacao)
        except ErroSenha as exc:
            st.error(str(exc))
            return
        if st.session_state.get("lembrar_neste_aparelho"):
            sessao.lembrar_login(st, repo, usuario["usuario"], segredo)  # o token antigo deste aparelho deixou de valer
        st.session_state["senha_trocada_ok"] = "Senha alterada. Vale para o monitor e para o atendimento. Nos outros aparelhos será preciso entrar de novo."
        st.rerun()
