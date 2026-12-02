"""
views/relatorio_recebimentos.py
================================
Relatório "Recebimento por Banco": tudo que foi baixado e entrou no banco, do Mercado Interno (MI) e do Externo (ME) numa só
lista, das organizações escolhidas, com a coluna Mercado (ações 196, 953 e a baixa de ND 434; QUERY_RECEBIMENTOS.sql), por período da data do banco,
com o banco que recebeu cada baixa.
"""

import datetime

import pandas as pd
import streamlit as st

from components.buttons import botao_exportar_excel
from components.cards import card_html, render_cards_row, render_tabela_html
from services.data_service import carregar_movimento_financeiro, carregar_organizacoes_recebimentos, carregar_recebimentos
from utils.pdf_conciliacao import nome_empresa
from utils.exporters import _FORMATO_CONTABIL, adicionar_aba_movimento, adicionar_aba_resumo_recebimentos, exportar_excel

_LIMITE_TELA = 1000          # linhas mostradas na tela; o Excel traz todas

# Larguras mínimas (com folga para o botão de filtro do cabeçalho); os identificadores ficam no formato Geral.
_LARGURAS = {"Organização": 42, "Cód. Filial": 13, "Ação": 48, "Cód_Banco": 14, "Documento": 17, "Cód. Agente": 14, "Mercado": 11, "Parcela": 10, "Valor Baixa": 16}
_COLUNAS_GERAL = ("Cód_Banco", "Documento", "Cód. Filial")

# coluna da consulta (já normalizada pelo data_service) -> título exibido
_COLUNAS = {
    "ORGANIZACAO": "Organização",
    "COD. FILIAL": "Cód. Filial",
    "ACAO": "Ação",
    "DATA BAIXA": "Data Baixa",
    "COD_BANCO": "Cód_Banco",
    "BANCO": "Banco",
    "DOCUMENTO": "Documento",
    "COD. AGENTE": "Cód. Agente",
    "NOME AGENTE": "Nome Agente",
    "MERCADO": "Mercado",
    "PARCELA": "Parcela",
    "VALOR BAIXA": "Valor Baixa",
}


def _formatar_numero(valor) -> str:
    try:
        if pd.isna(valor):
            return ""
        return f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return ""


def _ajustar_aba_baixas(xlsx: bytes) -> bytes:
    """Aba BAIXAS: código do banco e documento em formato Geral (sem separador de milhar), valor em formato
    contábil e larguras que não cortam o título da coluna."""
    from io import BytesIO
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    wb = load_workbook(BytesIO(xlsx))
    ws = wb["BAIXAS"]
    for idx, cel in enumerate(ws[1], start=1):
        letra = get_column_letter(idx)
        if cel.value in _LARGURAS:
            ws.column_dimensions[letra].width = max(ws.column_dimensions[letra].width or 0, _LARGURAS[cel.value])
        if cel.value in _COLUNAS_GERAL:
            for linha in range(2, ws.max_row + 1):
                ws.cell(linha, idx).number_format = "General"
        if cel.value == "Valor Baixa":
            for linha in range(2, ws.max_row + 1):
                ws.cell(linha, idx).number_format = _FORMATO_CONTABIL
    saida = BytesIO()
    wb.save(saida)
    return saida.getvalue()


def _pasta_vazia() -> bytes:
    """Pasta de trabalho sem abas úteis (a aba padrão é removida quando a MOVIMENTO entra)."""
    from io import BytesIO
    from openpyxl import Workbook

    saida = BytesIO()
    Workbook().save(saida)
    return saida.getvalue()


def _movimento_primeiro(xlsx: bytes) -> bytes:
    """Deixa a aba MOVIMENTO como primeira e tira a aba vazia padrão, se existir."""
    from io import BytesIO
    from openpyxl import load_workbook

    wb = load_workbook(BytesIO(xlsx))
    if "Sheet" in wb.sheetnames and len(wb.sheetnames) > 1:
        del wb["Sheet"]
    wb.move_sheet("MOVIMENTO", offset=-wb.sheetnames.index("MOVIMENTO"))
    wb.active = 0
    saida = BytesIO()
    wb.save(saida)
    return saida.getvalue()


def _periodo(dt_ini: datetime.date, dt_fim: datetime.date) -> str:
    return f"{dt_ini:%d/%m/%Y}" if dt_ini == dt_fim else f"{dt_ini:%d/%m/%Y} a {dt_fim:%d/%m/%Y}"


def render() -> None:
    _col_t, _col_at = st.columns([8, 1])
    with _col_t:
        st.title("Recebimento por Banco")
    with _col_at:
        st.markdown("<div style='margin-top:1.05rem'></div>", unsafe_allow_html=True)
        if st.button("🔄 Atualizar", key="rrm_atualizar", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

    hoje = datetime.date.today()
    with st.sidebar:
        st.caption("Recebimento por Banco")
        orgs_df = carregar_organizacoes_recebimentos()
        rotulos = {f"{int(r.ORG)} - {r.NOME or 'Org. ' + str(int(r.ORG))}": int(r.ORG) for r in orgs_df.itertuples()} \
            if not orgs_df.empty else {"6 - DEMO AGRICOLA COMERCIO E EXPORTACAO LTDA": 6}
        orgs_sel = st.multiselect("Organização", list(rotulos), default=[], key="rrm_org",
                                  placeholder="Selecione a organização",
                                  help="Escolha uma ou mais organizações para gerar o relatório.")
        dt_ini = st.date_input("Data inicial", value=hoje.replace(day=1), format="DD/MM/YYYY", key="rrm_ini")
        dt_fim = st.date_input("Data final", value=hoje, format="DD/MM/YYYY", key="rrm_fim")
        gerar = st.button("Gerar Relatório", use_container_width=True, key="rrm_gerar")

    if gerar:
        st.session_state["_rrm_gerou"] = True

    if not st.session_state.get("_rrm_gerou"):
        st.info("Selecione a organização e clique em **Gerar Relatório** na barra lateral para visualizar.")
        return

    if dt_ini > dt_fim:
        st.warning("A data inicial é maior que a data final.")
        return

    if not orgs_sel:
        st.info("Selecione ao menos uma organização na barra lateral.")
        return
    orgs_busca = tuple(sorted(rotulos[o] for o in orgs_sel))
    ini_txt, fim_txt = dt_ini.strftime("%d/%m/%Y"), dt_fim.strftime("%d/%m/%Y")
    with st.spinner("Carregando dados..."):
        mov = carregar_movimento_financeiro(ini_txt, fim_txt, orgs_busca)
    if mov is None or mov.empty:
        st.info("Nenhum recebimento no período.")
        return
    # o recebido no banco = entrada nas contas bancárias por baixa de cliente (ações 944, 434 e 981): é o movimento do banco, que fecha com o Mega
    mov = mov[(mov["TIPO"] == "Recebido") & mov["COD_ACAO"].isin([944, 434, 981])]
    if mov.empty:
        st.info("Nenhum recebimento no período.")
        return
    mov = mov.assign(NOME_BANCO=mov["BANCO"].str.split(" - ", n=1).str[-1])

    with st.sidebar:
        mercados = st.multiselect("Mercado", ["MI", "ME"], default=[], key="rrm_mercado",
                                  placeholder="Todos os mercados", help="Vazio traz MI e ME.")
        bancos = st.multiselect("Banco", sorted(mov["NOME_BANCO"].dropna().unique()), default=[], key="rrm_banco",
                                placeholder="Todos os bancos", help="Vazio traz todos os bancos.")
    if mercados:
        mov = mov[mov["MERCADO"].isin(mercados)]
    if bancos:
        mov = mov[mov["NOME_BANCO"].isin(bancos)]
    if mov.empty:
        st.info("Nenhum recebimento com os filtros selecionados.")
        return

    nomes = {int(r.ORG): nome_empresa(r.NOME) for r in orgs_df.itertuples()} if not orgs_df.empty else {}
    mov = mov.sort_values(["ORG", "FILIAL", "BANCO", "DATA", "NUM_BANCO", "NUM_CONTRAPARTIDA", "CLASSE", "CENTRO_CUSTO", "PROJETO"], kind="stable")
    org_nome = mov["ORG"].map(lambda c: nomes.get(int(c), str(c)))
    aba_mov = pd.DataFrame({
        "Organização": org_nome, "Filial": mov["FILIAL"].astype("Int64"), "Data": mov["DATA"], "Banco": mov["BANCO"],
        "Documento": mov["DOCUMENTO"], "Cód. Favorecido": mov["COD_FAVORECIDO"].astype("Int64"), "Favorecido": mov["FAVORECIDO"], "Valor": mov["VALOR"],
        "Natureza": mov["NATUREZA"], "Tipo": mov["TIPO"], "Ação": mov["ACAO"], "Classe": mov["CLASSE"], "Centro de custo": mov["CENTRO_CUSTO"],
        "Projeto": mov["PROJETO"], "Observação": mov["OBSERVACAO"], "Mercado": mov["MERCADO"], "Parcela": mov["PARCELA"]})

    render_cards_row([
        card_html("Qtd. Recebimentos", str(mov["NUM_CONTRAPARTIDA"].nunique()), cor_borda="#8B5CF6"),
        card_html("Valor Total", "R$ " + _formatar_numero(mov["VALOR"].sum()), cor_borda="#2ECC71"),
        card_html("Bancos", str(mov["BANCO"].nunique()), cor_borda="#378ADD"),
    ])

    st.divider()
    st.caption(f"{len(aba_mov)} linha(s) em {mov['NUM_CONTRAPARTIDA'].nunique()} recebimento(s).")
    tela = aba_mov.head(_LIMITE_TELA).copy()
    tela["Data"] = tela["Data"].dt.strftime("%d/%m/%Y")
    tela["Valor"] = tela["Valor"].apply(_formatar_numero)
    tela = tela.rename(columns={"Cód. Favorecido": "Cód. Fav."}).fillna("")
    render_tabela_html(tela, colunas_centralizar=["Filial", "Cód. Fav.", "Natureza", "Tipo", "Mercado", "Parcela"])
    if len(aba_mov) > _LIMITE_TELA:
        st.caption(f"A tela mostra as primeiras {_LIMITE_TELA} linhas de {len(aba_mov)}; o Excel traz todas.")

    # ── Excel: Resumo (do movimento) + Movimento ──
    resumo_df = (mov.assign(ORGANIZACAO=org_nome)
                 .groupby(["ORGANIZACAO", "NUM_BANCO", "NUM_CONTRAPARTIDA"], as_index=False, sort=False)
                 .agg(DATA=("DATA", "first"), BANCO=("NOME_BANCO", "first"), VALOR=("VALOR", "sum"))
                 .rename(columns={"ORGANIZACAO": "Organização", "DATA": "Data Baixa", "BANCO": "Banco", "VALOR": "Valor Baixa"}))
    # Excel: Resumo + MOVIMENTO (a aba vem sobre uma pasta vazia, cuja aba padrão é removida)
    arquivo = _movimento_primeiro(adicionar_aba_movimento(_pasta_vazia(), aba_mov))
    arquivo = adicionar_aba_resumo_recebimentos(
        arquivo, resumo_df, f"Recebimento por Banco - {_periodo(dt_ini, dt_fim)}",
        organizacoes=" | ".join(o.split(" - ", 1)[1] if " - " in o else o for o in orgs_sel),
    )
    botao_exportar_excel(
        arquivo, f"Recebimento_por_Banco_{dt_ini.strftime('%d-%m-%Y')}_a_{dt_fim.strftime('%d-%m-%Y')}.xlsx",
        key="rrm_export",
    )
