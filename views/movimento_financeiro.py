"""Movimento Financeiro (Tesouraria): o movimento dos bancos de todas as empresas, com a contrapartida, a classe, o centro de custo e o projeto de cada rateio.
Mesmo formato da tela Pendências de Conciliação: período com calendário (abre no mês vigente) e botão Gerar Relatório, organização (abre na Demo; sem nenhuma
marcada traz todas as empresas), filtros de banco, natureza e tipo, cards, resumo por banco, detalhe e Excel. Regras e vínculos em services/movimento_financeiro.py."""
import calendar
import datetime

import pandas as pd
import streamlit as st

from components.buttons import botoes_acao_row
from components.cards import render_tabela_html
from utils.exporters import exportar_excel
from utils.pdf_conciliacao import nome_empresa
from views.contas_receber import formatar_moeda

_LIMITE_TELA = 1000          # linhas mostradas no detalhe da tela; o Excel traz todas


def _valor_html(v: float) -> str:
    return f'<span style="color:#f3a3a2;font-weight:700">{formatar_moeda(v)}</span>' if v < 0 else f'<span style="font-weight:700">{formatar_moeda(v)}</span>'


def render(carregar, carregar_organizacoes) -> None:
    """`carregar(data_inicio, data_fim, orgs)` busca no banco o período e as organizações escolhidos (datas DD/MM/AAAA; `orgs` = tupla de códigos);
    `carregar_organizacoes()` lista as organizações do filtro."""
    c_t, c_at = st.columns([8, 1])
    with c_t:
        st.title("Movimento Financeiro")
    with c_at:
        st.markdown("<div style='margin-top:1.05rem'></div>", unsafe_allow_html=True)
        if st.button("🔄 Atualizar", key="mf_atualizar", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

    hoje = datetime.date.today()
    mes_vigente = (hoje.replace(day=1), hoje.replace(day=calendar.monthrange(hoje.year, hoje.month)[1]))
    orgs = carregar_organizacoes()
    if orgs is None or orgs.empty:
        st.warning("Não foi possível listar as organizações agora. Use Atualizar para tentar de novo.")
        return
    orgs = orgs.sort_values("COD_ORG").reset_index(drop=True)
    nomes_org = {int(c): nome_empresa(n) for c, n in zip(orgs["COD_ORG"], orgs["ORGANIZACAO"])}
    padrao = 6 if 6 in nomes_org else next(iter(nomes_org))
    with st.sidebar:
        st.caption("Movimento Financeiro")
        org_sel = st.multiselect("Organização", list(nomes_org), default=[padrao], key="mf_org", placeholder="Todas as empresas",
                                 format_func=lambda c: f"{c} - {nomes_org[c]}", help="Abre na Demo. Marque uma ou mais; sem nenhuma marcada, traz todas as empresas.")
        periodo = st.date_input("Data do lançamento (período)", value=mes_vigente, format="DD/MM/YYYY", key="mf_periodo",
                                help="Data prorrogada do lançamento no banco; abre no mês vigente. Só o período escolhido é buscado; o dia final entra.")
        gerar = st.button("Gerar Relatório", use_container_width=True, key="mf_gerar")
    if gerar:
        if isinstance(periodo, (tuple, list)) and len(periodo) == 2:
            st.session_state["_mf_periodo"] = (periodo[0], periodo[1])
            st.session_state["_mf_org"] = [int(c) for c in org_sel]
            getattr(carregar, "clear", lambda: None)()          # Gerar Relatório sempre refaz a consulta ao banco
        else:
            st.session_state.pop("_mf_periodo", None)
            st.session_state.pop("_mf_org", None)
            st.warning("Selecione a data inicial e a final do período na barra lateral e clique em Gerar Relatório.")
            return
    sel = st.session_state.get("_mf_periodo")
    if not sel:
        st.info("O período abre no **mês vigente** e a organização em **Demo**. Ajuste-os na barra lateral, se precisar (sem nenhuma organização marcada, o relatório traz "
                "**todas as empresas**), e clique em **Gerar Relatório**.")
        return
    dt_ini, dt_fim = sel
    guardada = st.session_state.get("_mf_org", [int(c) for c in org_sel])
    orgs_ger = [int(c) for c in (guardada if isinstance(guardada, (list, tuple)) else [guardada])]       # vazio = todas as empresas
    orgs_busca = tuple(orgs_ger) if orgs_ger else tuple(nomes_org)
    nome_org = ", ".join(nomes_org.get(c, str(c)) for c in orgs_ger) if orgs_ger else "Todas as empresas"
    st.caption(f"Organização: **{', '.join(f'{c} - ' + nomes_org.get(c, '') for c in orgs_ger) if orgs_ger else 'Todas as empresas'}** · período {dt_ini:%d/%m/%Y} a {dt_fim:%d/%m/%Y}")

    with st.spinner("Carregando o movimento financeiro..."):
        df = carregar(dt_ini.strftime("%d/%m/%Y"), dt_fim.strftime("%d/%m/%Y"), orgs_busca)
    if df is None or df.empty:
        st.success(f"Nenhum movimento de banco de {nome_org} entre {dt_ini:%d/%m/%Y} e {dt_fim:%d/%m/%Y}.")
        return
    df = df.assign(EMPRESA=df["ORG"].map(lambda c: nomes_org.get(int(c), str(c))))

    # ── Filtros (barra lateral): banco, natureza e tipo; valem para cards, resumo, tabela e Excel ──
    with st.sidebar:
        bancos = sorted(df["BANCO"].unique())
        banco_sel = st.multiselect("Banco", bancos, key="mf_banco_" + ("_".join(str(c) for c in sorted(orgs_ger)) or "todas"), placeholder="Todos os bancos")
        nat_sel = st.multiselect("Natureza", ["Crédito", "Débito"], key="mf_nat", placeholder="Débito e Crédito",
                                 help="Crédito = entrada na conta (como no extrato do banco); Débito = saída. Sem seleção, traz os dois.")
        tipo_sel = st.multiselect("Tipo", ["Pago", "Recebido", "Estorno", "Juros", "Desconto"], key="mf_tipo", placeholder="Todos os tipos",
                                  help="Pago (saída), Recebido (entrada) e Estorno (estorno de baixa a pagar, ação 113) são o que de fato mexeu no banco e somam com o valor do banco. Juros e Desconto são linhas à parte, que não somam.")
    d = df
    if banco_sel:
        d = d[d["BANCO"].isin(banco_sel)]
    if nat_sel:
        d = d[d["NATUREZA"].isin(nat_sel)]
    if tipo_sel:
        d = d[d["TIPO"].isin(tipo_sel)]
    if d.empty:
        st.info("Nenhuma linha para os filtros escolhidos.")
        return

    varias = d["EMPRESA"].nunique() > 1
    pago = d[d["TIPO"].isin(["Pago", "Recebido", "Estorno"])]            # o que mexeu no banco (soma com o valor do banco)
    st.divider()

    # ── Resumo por banco (só o que foi pago: soma com o banco) ──
    st.subheader("Resumo por banco")
    resumo = (pago.assign(_ENT=pago["VALOR"].where(pago["VALOR"] > 0, 0.0), _SAI=(-pago["VALOR"]).where(pago["VALOR"] < 0, 0.0))
              .groupby(["EMPRESA", "BANCO"], as_index=False)
              .agg(QTD=("NUM_BANCO", "nunique"), ENT=("_ENT", "sum"), SAI=("_SAI", "sum")).sort_values(["EMPRESA", "BANCO"]))
    tela_resumo = pd.DataFrame({
        **({"Empresa": resumo["EMPRESA"]} if varias else {}),
        "Banco": resumo["BANCO"], "Lançamentos": resumo["QTD"].astype(int),
        "Débitos": resumo["SAI"].map(lambda v: formatar_moeda(v) if v else "—"), "Créditos": resumo["ENT"].map(lambda v: formatar_moeda(v) if v else "—")})
    render_tabela_html(tela_resumo, colunas_moeda=["Débitos", "Créditos"], colunas_centralizar=["Lançamentos"], altura=300)
    st.divider()

    # ── Detalhe ──
    c_tit, c_qtd = st.columns([6, 1], vertical_alignment="center")
    with c_tit:
        st.subheader("Movimento")
    with c_qtd:
        st.caption(f"{len(d)} linha(s)")
    d = d.sort_values(["EMPRESA", "BANCO", "DATA", "NUM_BANCO", "NUM_CONTRAPARTIDA", "CLASSE", "CENTRO_CUSTO", "PROJETO"], kind="stable")
    tela_d = d.head(_LIMITE_TELA)
    nat_html = tela_d["NATUREZA"].map(lambda n: f'<span style="color:{"#6fd69a" if n == "Crédito" else "#f3a3a2"}">{n}</span>')
    tela = pd.DataFrame({
        **({"Empresa": tela_d["EMPRESA"]} if varias else {}),
        "Data": tela_d["DATA"].dt.strftime("%d/%m/%Y"), "Banco": tela_d["BANCO"], "Documento": tela_d["DOCUMENTO"],
        "Cód. Fav.": tela_d["COD_FAVORECIDO"].astype("Int64"), "Favorecido": tela_d["FAVORECIDO"], "Valor": tela_d["VALOR"].map(_valor_html), "Natureza": nat_html, "Tipo": tela_d["TIPO"],
        "Ação": tela_d["ACAO"], "Classe": tela_d["CLASSE"], "Centro de custo": tela_d["CENTRO_CUSTO"], "Projeto": tela_d["PROJETO"], "Observação": tela_d["OBSERVACAO"]})
    render_tabela_html(tela.fillna(""), colunas_moeda=["Valor"], colunas_centralizar=["Cód. Fav."], altura=480)
    if len(d) > _LIMITE_TELA:
        st.caption(f"A tela mostra as primeiras {_LIMITE_TELA} linhas de {len(d)}; o Excel traz todas.")

    # ── Excel (gerado só no clique) ──
    excel_df = pd.DataFrame({
        "Empresa": d["EMPRESA"], "Data": d["DATA"], "Banco": d["BANCO"], "Documento": d["DOCUMENTO"],
        "Cód. Favorecido": d["COD_FAVORECIDO"].astype("Int64"), "Favorecido": d["FAVORECIDO"], "Valor": d["VALOR"], "Natureza": d["NATUREZA"], "Tipo": d["TIPO"],
        "Ação": d["ACAO"], "Classe": d["CLASSE"], "Centro de custo": d["CENTRO_CUSTO"], "Projeto": d["PROJETO"], "Observação": d["OBSERVACAO"]})
    sufixo = (nome_org.split()[0].title() if len(orgs_ger) == 1 else "Todas" if not orgs_ger else "Varias") + "_"
    base_nome = f"Movimento_Financeiro_{sufixo}{datetime.date.today():%d-%m-%Y}"
    botoes_acao_row(
        excel={"data": lambda: exportar_excel(excel_df, "MOVIMENTO", colunas_moeda=("Valor",), colunas_negativo_vermelho=("Valor",),
                                              colunas_centralizar=("Data", "Natureza", "Tipo", "Cód. Favorecido"),
                                              titulo_planilha=f"Movimento financeiro - {dt_ini:%d/%m/%Y} a {dt_fim:%d/%m/%Y}"),
               "file_name": f"{base_nome}.xlsx", "key": "mf_excel"},
    )
