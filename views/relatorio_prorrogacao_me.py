"""
views/relatorio_prorrogacao_me.py
=================================
Relatório Prorrogação - ME: títulos em aberto do Mercado Externo com a situação da data de prorrogação.
Título com prorrogação vencida (anterior a hoje) = VENCIDO e Faturamento Bloqueado = SIM; prorrogação de hoje em
diante = A VENCER e Faturamento Bloqueado = NÃO (mesma regra de vencimento do painel: vence hoje ainda é A VENCER).

Colunas: NF - Cód. - Cliente - Prorrogado - Situação Prorrogado - Faturamento Bloqueado.
Filtros na barra lateral (cliente, período da prorrogação e situação) aparecem ao clicar em Gerar Relatório e depois atualizam sozinhos; o Excel fica na tela principal, com o que está filtrado.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from components.buttons import botao_exportar_excel
from components.cards import render_tabela_html
from utils.exporters import exportar_excel

_COLUNAS = ["NF", "Cód.", "Cliente", "Prorrogado", "Situação Prorrogado", "Faturamento Bloqueado"]
_COR_VENCIDO, _COR_A_VENCER = "#E24B4A", "#22c55e"


def _nf_numerica(nf: pd.Series) -> pd.Series:
    """Número da nota como número (formato Geral no Excel); se alguma nota não for numérica, mantém tudo como texto."""
    txt = nf.astype(str).str.strip()
    num = pd.to_numeric(txt, errors="coerce")
    return num.astype("int64") if num.notna().all() else txt


def _base(df: pd.DataFrame) -> pd.DataFrame:
    """Títulos em aberto do Mercado Externo, com a Situação Prorrogado e o Faturamento Bloqueado calculados."""
    if df is None or df.empty or "MERCADO" not in df.columns:
        return pd.DataFrame(columns=_COLUNAS)
    me = df[df["MERCADO"] == "ME"].copy()
    if "SALDO_EM_ABERTO" in me.columns:
        me = me[me["SALDO_EM_ABERTO"] > 0]
    if me.empty:
        return pd.DataFrame(columns=_COLUNAS)
    prorrogado = pd.to_datetime(me["PRORROGADO"], errors="coerce")
    if "VENCIMENTO" in me.columns:                      # sem prorrogação informada vale o vencimento original
        prorrogado = prorrogado.fillna(pd.to_datetime(me["VENCIMENTO"], errors="coerce"))
    hoje = pd.Timestamp.today().normalize()
    vencido = prorrogado < hoje
    out = pd.DataFrame({
        "NF": _nf_numerica(me["NF"]),
        "Cód.": pd.to_numeric(me["COD_CLIENTE"], errors="coerce").fillna(0).astype(int),
        "Cliente": me["CLIENTE"].astype(str).str.strip(),
        "Prorrogado": prorrogado,
        "Situação Prorrogado": vencido.map({True: "VENCIDO", False: "A VENCER"}),
        "Faturamento Bloqueado": vencido.map({True: "SIM", False: "NÃO"}),
    })
    out = out[prorrogado.notna()]
    return out.sort_values(["Prorrogado", "NF"]).reset_index(drop=True)


def _html_tabela(df: pd.DataFrame) -> pd.DataFrame:
    """Versão para a tela: data dd/mm/aaaa e a situação e o bloqueio coloridos (só a fonte, sem fundo)."""
    t = df.copy()
    t["Cód."] = t["Cód."].astype(str)
    t["Prorrogado"] = t["Prorrogado"].dt.strftime("%d/%m/%Y")
    for col in ("Situação Prorrogado", "Faturamento Bloqueado"):
        t[col] = [f'<span style="color:{_COR_VENCIDO if s == "VENCIDO" else _COR_A_VENCER};font-weight:600">{v}</span>'
                  for s, v in zip(df["Situação Prorrogado"], df[col])]
    return t


def render(df: pd.DataFrame):
    base = _base(df)

    with st.sidebar:
        st.caption("Relatório Prorrogação - ME")
        opcoes = sorted({f"{c} - {n}" for c, n in zip(base["Cód."], base["Cliente"])}, key=lambda x: x.split(" - ", 1)[1])
        clientes = st.multiselect("Cliente", opcoes, key="rpme_clientes", placeholder="Todos os clientes")
        d_de = st.date_input("Prorrogado de", value=None, format="DD/MM/YYYY", key="rpme_de")
        d_ate = st.date_input("Prorrogado até", value=None, format="DD/MM/YYYY", key="rpme_ate")
        situacao = st.selectbox("Situação", ["Todas", "VENCIDO", "A VENCER"], key="rpme_sit")
        gerar = st.button("Gerar Relatório", width="stretch", key="rpme_gerar")

    # A tabela só aparece depois do primeiro clique em Gerar Relatório; daí em diante qualquer mudança nos filtros atualiza sozinha.
    if gerar:
        st.session_state["_rpme_gerou"] = True

    _col_tit, _col_at = st.columns([8, 1.4])
    with _col_tit:
        st.title("Relatório Prorrogação - ME")
    with _col_at:
        st.markdown("<div style='margin-top:1.05rem'></div>", unsafe_allow_html=True)
        if st.button("🔄 Atualizar", key="rpme_atualizar", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

    if base.empty:
        st.info("Nenhum título em aberto do Mercado Externo.")
        return
    if not st.session_state.get("_rpme_gerou"):
        st.info("Escolha os filtros na barra lateral (ou deixe em branco para todos) e clique em **Gerar Relatório**.")
        return

    filtrado = base
    if clientes:
        cods = {int(c.split(" - ", 1)[0]) for c in clientes}
        filtrado = filtrado[filtrado["Cód."].isin(cods)]
    if d_de:
        filtrado = filtrado[filtrado["Prorrogado"] >= pd.Timestamp(d_de)]
    if d_ate:
        filtrado = filtrado[filtrado["Prorrogado"] <= pd.Timestamp(d_ate)]
    if situacao != "Todas":
        filtrado = filtrado[filtrado["Situação Prorrogado"] == situacao]

    st.caption(f"Títulos em aberto do Mercado Externo · {len(filtrado)} de {len(base)} título(s) nos filtros · "
               "prorrogação vencida = faturamento bloqueado")
    if filtrado.empty:
        st.warning("Nenhum título nos filtros escolhidos.")
        return
    render_tabela_html(_html_tabela(filtrado),
                       colunas_centralizar=["Cód.", "Prorrogado", "Situação Prorrogado", "Faturamento Bloqueado"])

    # Exportar para Excel na tela principal, com o que está filtrado.
    excel = exportar_excel(
        filtrado, "PRORROGACAO ME", colunas_situacao_sem_fundo=("Situação Prorrogado",),
        colunas_cor_por_situacao=("Faturamento Bloqueado",),
        colunas_centralizar=("Cód.", "Prorrogado", "Situação Prorrogado", "Faturamento Bloqueado"),
        titulo_planilha="Relatório Prorrogação - ME")
    st.markdown("<div style='margin-top:16px'></div>", unsafe_allow_html=True)
    col_xl, _ = st.columns([1, 5])
    with col_xl:
        botao_exportar_excel(excel, f"Relatorio Prorrogacao - ME {pd.Timestamp.today():%d-%m-%Y}.xlsx",
                             key="rpme_excel", use_container_width=True)
