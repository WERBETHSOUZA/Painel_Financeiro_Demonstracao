"""
views/relatorio_movimentacao_financeira.py
==========================================
Extrato de Movimentação Financeira Bancária — consulta on-demand por
número de conta, período e PAD. Exporta Excel e PDF.
"""

import socket

import pandas as pd
import streamlit as st
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, PageBreak, KeepTogether
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT

from components.buttons import botao_exportar_excel
from utils.pdf_extrato_mega import gerar_pdf_extrato_mega

# PADs buscados simultaneamente na query (1=DEMO, 3=EMPRESA B)
_PAD1 = 1
_PAD2 = 3
_ORG_EMPRESA_B = 31   # EMPRESA B: o cadastro dela é o PAD 3 (ver a consulta)

_SQL_PATH = Path(__file__).parent.parent / "query" / "QUERY_MOVIMENTACAO_FINANCEIRA.sql"


def _label_org(df_b: "pd.DataFrame") -> str:
    """Título com a consolidadora, no formato do Mega ('0000025 - WANTEL TECNOLOGIA - CONSOLIDADORA FISCAL'),
    a partir do DataFrame da conta; string vazia se não houver."""
    cod  = df_b["COD_ORG"].dropna().unique()  if "COD_ORG"  in df_b.columns else []
    nome = df_b["NOME_ORG"].dropna().unique() if "NOME_ORG" in df_b.columns else []
    cod_s  = f"{int(cod[0]):07d}" if len(cod)  else ""
    nome_s = str(nome[0])      if len(nome) else ""
    if cod_s and nome_s:
        return f"{cod_s} - {nome_s}"
    return nome_s or cod_s


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fmt_brl(valor, vazio="") -> str:
    try:
        if valor is None or pd.isna(valor):
            return vazio
        v = float(valor)
        return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return vazio


def _fmt_data(valor) -> str:
    try:
        if valor is None or pd.isna(valor):
            return ""
        return valor.strftime("%d/%m/%Y") if hasattr(valor, "strftime") else str(valor)
    except Exception:
        return ""


def _tipo_linha(row) -> str:
    linha = str(row.get("LINHA", "") or "")
    acao  = str(row.get("ACAO",  "") or "")
    if linha == "SALDO ANTERIOR":     return "saldo_ant"
    if acao  == "SALDO TOTAL DO DIA": return "total_dia"
    if acao  == "SALDO TOTAL DO MES": return "total_mes"
    return "lancamento"


def _nome_aba_seguro(nome: str) -> str:
    """Remove caracteres inválidos em nomes de aba do Excel."""
    return nome.translate(str.maketrans('/\\?*[]:', '       ')).strip()[:31]


def _atualizar_dados() -> None:
    st.cache_data.clear()
    st.session_state.pop("_rmf_df", None)


def _limpar_texto_df(df: pd.DataFrame) -> pd.DataFrame:
    """Troca por espaço os caracteres de controle que o Excel não aceita (ex.: no histórico digitado no Mega)."""
    df = df.copy()
    for col in df.select_dtypes(include="object").columns:
        df[col] = df[col].map(lambda v: ILLEGAL_CHARACTERS_RE.sub(" ", v) if isinstance(v, str) else v)
    return df


def _s(val) -> str:
    """Converte valor para string segura, retornando '' para None/NaN."""
    if val is None:
        return ""
    try:
        if pd.isna(val):
            return ""
    except (TypeError, ValueError):
        pass
    return str(val)


def _parse_contas(raw: str) -> list[int]:
    """Converte string de contas separadas por vírgula/nova linha em lista de ints."""
    contas = []
    for part in raw.replace("\n", ",").split(","):
        part = part.strip()
        if part.isdigit():
            contas.append(int(part))
    return contas


# ── Carregamento ──────────────────────────────────────────────────────────────

def _carregar_uma_conta(dt_ini: date, dt_fim: date, conta: int) -> pd.DataFrame:
    sql = _SQL_PATH.read_text(encoding="utf-8").strip().rstrip(";")
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.arraysize = 5000
            cur.prefetchrows = 5000
            cur.execute(sql, {
                "DT_INI": dt_ini, "DT_FIM": dt_fim,
                "PAD1": _PAD1, "PAD2": _PAD2, "ORG_EMPRESA_B": _ORG_EMPRESA_B,
                "CONTA_INI": conta, "CONTA_FIM": conta,
            })
            colunas = [col[0] for col in cur.description]
            dados = cur.fetchall()
    return _normalizar_colunas(pd.DataFrame(dados, columns=colunas))


def _carregar_dados(dt_ini: date, dt_fim: date, contas: list[int]) -> pd.DataFrame:
    frames = []
    for conta in contas:
        df_i = _carregar_uma_conta(dt_ini, dt_fim, conta)
        if not df_i.empty:
            frames.append(df_i)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _dados_conta(pad: int, conta: int) -> tuple[str, str, str]:
    """Agência, número da conta (GLO_CONTASFIN, como o Mega mostra no cabeçalho: '3433-9' e '6867        -5') e o nome fantasia da conta (GLO_AGENTES.AGN_ST_FANTASIA)."""
    try:
        with _get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT CFI.CTAAGE_ST_NUMERO, CFI.CTA_ST_NUMERO,
                                      (SELECT AGN.AGN_ST_FANTASIA FROM DEMO.GLO_AGENTES AGN
                                        WHERE AGN.AGN_TAB_IN_CODIGO = CFI.AGN_TAB_IN_CODIGO AND AGN.AGN_PAD_IN_CODIGO = CFI.AGN_PAD_IN_CODIGO
                                          AND AGN.AGN_IN_CODIGO = CFI.AGN_IN_CODIGO AND ROWNUM = 1)
                                 FROM DEMO.GLO_CONTASFIN CFI
                                WHERE CFI.AGN_TAB_IN_CODIGO = 53 AND CFI.AGN_PAD_IN_CODIGO = :p AND CFI.AGN_IN_CODIGO = :c""",
                            {"p": int(pad), "c": int(conta)})
                r = cur.fetchone()
        return (str(r[0] or ""), str(r[1] or ""), str(r[2] or "")) if r else ("", "", "")
    except Exception:
        return ("", "", "")


@st.cache_data(ttl=3600, show_spinner=False)
def _conta_contabil(pad: int, conta: int) -> str:
    """Conta contábil do agente financeiro (vínculo GLO_CONTASAGENTES > CON_PLANO_CONTA): 'conta longa|reduzido com 5 dígitos|descrição' (ex.: '11101020003|00015|SANTANDER ...'); vazio se não achar."""
    try:
        with _get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT PLA.PLA_ST_EXTENSO, CAG.PLA_IN_REDUZIDO, PLA.PLA_ST_DESCRICAO
                                 FROM DEMO.GLO_CONTASAGENTES CAG
                                 JOIN DEMO.CON_PLANO_CONTA PLA ON PLA.PLA_TAB_IN_CODIGO = CAG.PLA_TAB_IN_CODIGO AND PLA.PLA_PAD_IN_CODIGO = CAG.PLA_PAD_IN_CODIGO
                                  AND PLA.PLA_IDE_ST_CODIGO = CAG.PLA_IDE_ST_CODIGO AND PLA.PLA_IN_REDUZIDO = CAG.PLA_IN_REDUZIDO
                                WHERE CAG.AGN_TAB_IN_CODIGO = 53 AND CAG.AGN_PAD_IN_CODIGO = :p AND CAG.AGN_IN_CODIGO = :c AND CAG.TCTA_ST_CODIGO = 'AGN'
                                ORDER BY PLA.PLA_ST_EXTENSO""", {"p": int(pad), "c": int(conta)})
                r = cur.fetchone()
        return f"{r[0]}|{int(r[1]):05d}|{r[2]}" if r else ""
    except Exception:
        return ""


def _resumo_conta(df_b: pd.DataFrame) -> dict:
    """Os mesmos valores do card da conta (saldo anterior/final, rendimentos, aplicações, resgates, IOF e IRRF), para o bloco de resumo do PDF "Relatório MEGA (resumo)"."""
    lcts = df_b[df_b["LINHA"] == "LANCAMENTO"]
    sa = df_b.loc[df_b["LINHA"] == "SALDO ANTERIOR", "SALDO"]
    saldo_ant = float(sa.iloc[0]) if not sa.empty else 0.0
    tot = _totais_aplic_resg(lcts)
    mes = df_b.loc[df_b["ACAO"] == "SALDO TOTAL DO MES", "SALDO"]
    saldo_fin = float(mes.iloc[0]) if not mes.empty else saldo_ant + tot["s_aplic"] + tot["s_resg"]
    rend = lcts["ACAO"].str.contains(r"rendimento", case=False, na=False, regex=True)
    tot_rend = float(lcts.loc[rend & (lcts["NATUREZA"] == "CREDITO"), "VALOR"].sum())
    ii = _iof_irrf(lcts)
    return {"saldo_anterior": saldo_ant, "rendimentos": tot_rend, "aplicacoes": tot["aplic"], "saldo_final": saldo_fin,
            "iof": ii["iof"], "irrf": ii["irrf"], "resgates": tot["resg"]}


def _exportar_pdf_mega(df: pd.DataFrame, dt_ini: date, dt_fim: date, usuario: str = "", com_resumo: bool = False) -> bytes:
    """PDF no layout do relatório "Extrato Movimentação Conta" do Mega (botão Exportar MEGA): uma conta após a outra, na ordem do Mega (semana e nº do lançamento).
    Com `com_resumo` (botão Relatório MEGA (resumo)) traz, no topo da 1ª página de cada conta, o bloco de resumo do card."""
    contas = []
    for (pad, cod), df_b in df.groupby(["COD_PAD", "COD_CONTA"], sort=True):
        ant = df_b[df_b["LINHA"] == "SALDO ANTERIOR"]
        agencia, numero, fantasia = _dados_conta(pad, cod)
        nome_conta_df = df_b["NOME_CONTA"].dropna()
        banco = df_b["BANCO"].dropna()
        contas.append({
            "lancamentos": df_b[df_b["LINHA"] == "LANCAMENTO"], "saldo_anterior": float(ant["SALDO"].iloc[0]) if len(ant) else 0.0,
            "titulo": _label_org(df_b) or str(cod), "banco": str(banco.iloc[0]) if len(banco) else "", "agencia": agencia, "numero_conta": numero,
            "nome_conta": fantasia or (str(nome_conta_df.iloc[0]) if len(nome_conta_df) else ""), "cod_conta": int(cod),
            "resumo": ({**_resumo_conta(df_b), "conta_contabil": _conta_contabil(pad, cod)}) if com_resumo else None})
    try:
        computador = socket.gethostname()
    except Exception:
        computador = ""
    return gerar_pdf_extrato_mega(contas, dt_ini, dt_fim, usuario=usuario, computador=computador, com_resumo=com_resumo)


# ── Cards resumo ──────────────────────────────────────────────────────────────

def _card(titulo: str, valor: str, cor: str, subtitulo: str = "") -> str:
    sub = f'<div style="font-size:10px;color:{cor};margin-top:2px;">{subtitulo}</div>' if subtitulo else ""
    return (
        f'<div style="background:var(--secondary-background-color);border:1px solid {cor};border-radius:8px;'
        f'padding:10px 14px;margin-bottom:6px;">'
        f'<div style="font-size:11px;color:var(--ibc-card-cinza,#a0a0a0);">{titulo}</div>'
        f'<div style="font-size:15px;font-weight:700;color:var(--text-color);">{valor}</div>'
        f'{sub}</div>'
    )


_ACAO_APLIC_TOT   = "GERAL - Aplicação Financeira"
_ACAO_RESGATE_TOT = "GERAL - Resgate de Aplicação Financeira"


def _totais_aplic_resg(lcts: pd.DataFrame) -> dict:
    """Aplicações e resgates da conta, sempre em valor positivo, com o lado (Crédito/Débito) em que aparecem.
    Na conta de aplicação (Rende Fácil) a aplicação é crédito e o resgate é débito; na conta corrente é o contrário."""
    acao = lcts["ACAO"].str.strip()
    ap, rg = lcts[acao == _ACAO_APLIC_TOT], lcts[acao == _ACAO_RESGATE_TOT]
    s_ap, s_rg = float(ap["VALOR"].sum()), float(rg["VALOR"].sum())
    return {
        "aplic": abs(s_ap), "lado_aplic": "Crédito" if s_ap >= 0 else "Débito", "qtd_aplic": len(ap), "s_aplic": s_ap,
        "resg": abs(s_rg), "lado_resg": "Crédito" if s_rg > 0 else "Débito", "qtd_resg": len(rg), "s_resg": s_rg,
    }


_MASCARA_IOF_IR = r"IOF|I\.R\.|IRRF|\bIR\b"


def _iof_irrf(lcts: pd.DataFrame) -> dict:
    """IOF e IRRF da conta, só pelas CLASSES do rateio: classe 277 = IOF e classe 389 = IRRF a Recuperar. O que for lançado em outra classe (ex.: 1356, IRRF s/ Operações
    de Câmbio) não é considerado. Olha os lançamentos cuja ação cita IOF ou IR (ações 131 e 387); a consulta traz o valor de cada classe (VALOR_IOF e VALOR_IRRF) a partir dos
    lançamentos de contrapartida da mesma operação. O total é IOF + IRRF."""
    m = lcts["ACAO"].str.contains(_MASCARA_IOF_IR, case=False, na=False, regex=True)
    sel = lcts[m]
    iof = irrf = 0.0
    if len(sel) and "VALOR_IOF" in sel.columns:
        sinal = sel["VALOR"].apply(lambda v: 1 if v > 0 else -1)
        iof = float(abs((sel["VALOR_IOF"].fillna(0) * sinal).sum()))
        irrf = float(abs((sel["VALOR_IRRF"].fillna(0) * sinal).sum())) if "VALOR_IRRF" in sel.columns else 0.0
    return {"total": round(iof + irrf, 2), "iof": round(iof, 2), "irrf": round(irrf, 2), "qtd": int(m.sum())}


def _titulo_org_html(df_b: pd.DataFrame) -> str:
    """Linha de título com a consolidadora (mesmo texto do cabeçalho do PDF e do Excel)."""
    org = _label_org(df_b)
    return (f'<div style="font-size:16px;font-weight:700;color:#ffffff;margin:2px 0 8px 0;">{org}</div>'
            if org else "")


def _cards_conta(df_b: pd.DataFrame, periodo: str = "") -> None:
    """Renderiza a identificação e o resumo (3 colunas x 2 linhas) de UMA conta (df_b já filtrado)."""
    lcts = df_b[df_b["LINHA"] == "LANCAMENTO"]
    sa   = df_b.loc[df_b["LINHA"] == "SALDO ANTERIOR", "SALDO"]
    saldo_ant = float(sa.iloc[0]) if not sa.empty else 0.0

    tot = _totais_aplic_resg(lcts)
    tot_cred, tot_deb = tot["aplic"], tot["resg"]
    qtd_cred, qtd_deb = tot["qtd_aplic"], tot["qtd_resg"]

    linha_mes = df_b[df_b["ACAO"] == "SALDO TOTAL DO MES"]
    saldo_fin = float(linha_mes["SALDO"].iloc[0]) if not linha_mes.empty else (saldo_ant + tot["s_aplic"] + tot["s_resg"])

    rend_mask = lcts["ACAO"].str.contains(r"rendimento", case=False, na=False, regex=True)
    tot_rend  = float(lcts.loc[rend_mask & (lcts["NATUREZA"] == "CREDITO"), "VALOR"].sum())
    _ii       = _iof_irrf(lcts)
    tot_iof   = _ii["total"]
    qtd_rend  = int(rend_mask.sum())
    qtd_iof   = _ii["qtd"]

    # Mesma ordem do PDF e do Excel: saldos na 1ª coluna, rendimento e IOF na 2ª, aplicações e resgates na 3ª.
    def _detalhe(lado: str, qtd: int) -> str:
        return f" <span style='font-weight:400;font-size:11px;color:#8fa3c4;'>({lado} · {qtd})</span>"

    celulas = [
        ("SALDO ANTERIOR", saldo_ant), ("RENDIMENTOS", tot_rend),
        ("APLICAÇÕES" + _detalhe(tot["lado_aplic"], qtd_cred), tot_cred),
        ("SALDO FINAL", saldo_fin), ("TOTAL IOF / IR", tot_iof, [("IOF", _ii["iof"]), ("IRRF", _ii["irrf"])]),
        ("RESGATES" + _detalhe(tot["lado_resg"], qtd_deb), tot_deb),
    ]
    _borda = "border-left:1px solid #22385e;"
    def _bloco(i: int, cel: tuple) -> str:
        titulo, valor = cel[0], cel[1]
        sub = cel[2] if len(cel) > 2 else []
        base = f'padding:6px 12px;{_borda if i % 3 else ""}{"border-bottom:1px solid #22385e;" if i < 3 else ""}'
        linha1 = (f'<span style="font-size:13px;font-weight:700;letter-spacing:0.3px;color:#a9d4f5;">{titulo}</span>'
                  f'<span style="font-size:14px;font-weight:700;color:#ffffff;white-space:nowrap;">{_fmt_brl(valor, "0,00")}</span>')
        if not sub:
            return f'<div style="{base}display:flex;justify-content:space-between;align-items:baseline;gap:8px;">{linha1}</div>'
        # linha 1: TOTAL IOF / IR e o valor; linha 2: "IOF 13,87  -  IRRF 1,40" (letra pequena, altura de linha justa: o card não cresce em altura)
        itens = f'<span style="color:#8fa3c4;">-</span>'.join(
            f'<span>{t} <b style="color:#c8d8e8;white-space:nowrap;">{_fmt_brl(v, "0,00")}</b></span>' for t, v in sub)
        extra = f'<div style="display:flex;justify-content:flex-start;gap:6px;font-size:11px;line-height:1.25;color:#8fa3c4;margin-top:1px;">{itens}</div>'
        return f'<div style="{base}"><div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;">{linha1}</div>{extra}</div>'

    blocos = "".join(_bloco(i, cel) for i, cel in enumerate(celulas))

    cod_conta  = df_b["COD_CONTA"].dropna().unique()  if "COD_CONTA"  in df_b.columns else []
    nome_conta = df_b["NOME_CONTA"].dropna().unique() if "NOME_CONTA" in df_b.columns else []
    _rot = "font-weight:700;color:#a9d4f5;"
    _cc_painel = ""
    if len(cod_conta) and "COD_PAD" in df_b.columns and df_b["COD_PAD"].notna().any():
        _cc = _conta_contabil(int(df_b["COD_PAD"].dropna().iloc[0]), int(cod_conta[0])).split("|")       # conta longa, reduzido e descrição (a descrição já vem em "Nome")
        if len(_cc) >= 2:
            _cc_painel = f'{_cc[0]} <span style="{_rot}">Reduzido:</span> {_cc[1]}'
    ident = (
        '<div style="display:flex;flex-wrap:wrap;gap:4px 28px;border:1px solid #2f4a7a;border-radius:8px;'
        'padding:8px 14px;margin-bottom:8px;font-size:13px;color:#ffffff;">'
        + (f'<div><span style="{_rot}">Código da Conta:</span> {int(cod_conta[0])}</div>' if len(cod_conta) else "")
        + (f'<div><span style="{_rot}">Conta Contábil:</span> {_cc_painel}</div>' if _cc_painel else "")
        + (f'<div><span style="{_rot}">Nome:</span> {nome_conta[0]}</div>' if len(nome_conta) else "")
        + (f'<div><span style="{_rot}">Período:</span> {periodo}</div>' if periodo else "")
        + '</div>'
    )
    st.markdown(
        _titulo_org_html(df_b) + ident
        + f'<div style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border:1px solid #2f4a7a;'
          f'border-radius:8px;overflow:hidden;margin-bottom:10px;">{blocos}</div>',
        unsafe_allow_html=True,
    )


def _tabela_resumo_html(chaves_tbl: list, df: pd.DataFrame) -> None:
    """Tabela resumo geral com uma linha por conta (exibida na aba Resumo)."""
    _ACAO_APLIC   = "GERAL - Aplicação Financeira"
    _ACAO_RESGATE = "GERAL - Resgate de Aplicação Financeira"

    _TH = ("padding:7px 10px;background:#1B3A6B;color:#fff;font-weight:600;"
           "font-size:11px;white-space:nowrap;text-align:right;")
    _TH_L = _TH + "text-align:left;"
    _TD   = "padding:6px 10px;border-bottom:1px solid #2a3350;white-space:nowrap;font-size:12px;"

    cab = (f'<th style="{_TH_L}">Conta</th>'
           f'<th style="{_TH_L}">Nome</th>'
           f'<th style="{_TH}">Saldo Inicial</th>'
           f'<th style="{_TH}">Aplicações</th>'
           f'<th style="{_TH}">Resgates</th>'
           f'<th style="{_TH}">Rendimentos</th>'
           f'<th style="{_TH}">Total IOF / IR</th>'
           f'<th style="{_TH}">IOF</th>'
           f'<th style="{_TH}">IRRF</th>'
           f'<th style="{_TH}">Saldo Final</th>')

    linhas = ""
    tot = [0.0] * 8
    for _pad, _c, _lbl in chaves_tbl:
        df_b  = df[(df["COD_PAD"] == _pad) & (df["COD_CONTA"] == _c)]
        lcts  = df_b[df_b["LINHA"] == "LANCAMENTO"]
        sa    = df_b.loc[df_b["LINHA"] == "SALDO ANTERIOR", "SALDO"]
        mes   = df_b.loc[df_b["ACAO"] == "SALDO TOTAL DO MES", "SALDO"]
        s_ant = float(sa.iloc[0])  if not sa.empty  else 0.0
        s_fin = float(mes.iloc[0]) if not mes.empty else 0.0
        _t    = _totais_aplic_resg(lcts)
        aplic, resg = _t["aplic"], _t["resg"]
        rnd_m = lcts["ACAO"].str.contains(r"rendimento", case=False, na=False, regex=True)
        rend  = float(lcts.loc[rnd_m & (lcts["NATUREZA"] == "CREDITO"), "VALOR"].sum())
        _ii   = _iof_irrf(lcts)
        iof, iof_so, irrf = _ii["total"], _ii["iof"], _ii["irrf"]
        for i, v in enumerate([s_ant, aplic, resg, rend, iof, iof_so, irrf, s_fin]):
            tot[i] += v
        c_aplic = "#22c55e" if aplic else "#c8d8e8"
        c_resg  = "#E24B4A" if resg  else "#c8d8e8"
        c_rend  = "#22c55e" if rend  else "#c8d8e8"
        linhas += (
            f'<tr>'
            f'<td style="{_TD}color:#7aabdb;font-weight:600;text-align:center;">{int(_c)}</td>'
            f'<td style="{_TD}color:#e0e0e0;">{_lbl}</td>'
            f'<td style="{_TD}color:#c8d8e8;text-align:right;">{_fmt_brl(s_ant)}</td>'
            f'<td style="{_TD}color:{c_aplic};text-align:right;">{_fmt_brl(aplic)}</td>'
            f'<td style="{_TD}color:{c_resg};text-align:right;">{_fmt_brl(resg)}</td>'
            f'<td style="{_TD}color:{c_rend};text-align:right;">{_fmt_brl(rend)}</td>'
            f'<td style="{_TD}color:#c8d8e8;text-align:right;">{_fmt_brl(iof)}</td>'
            f'<td style="{_TD}color:#c8d8e8;text-align:right;">{_fmt_brl(iof_so)}</td>'
            f'<td style="{_TD}color:#c8d8e8;text-align:right;">{_fmt_brl(irrf)}</td>'
            f'<td style="{_TD}color:#c8d8e8;text-align:right;">{_fmt_brl(s_fin)}</td>'
            f'</tr>'
        )
    _T_TOT = ("padding:7px 10px;border-top:2px solid #1B3A6B;background:#1a2a4a;"
              "font-weight:700;color:#a9d4f5;white-space:nowrap;text-align:right;")
    linhas += (
        f'<tr>'
        f'<td colspan="2" style="{_T_TOT}text-align:left;">TOTAL GERAL</td>'
        + "".join(f'<td style="{_T_TOT}">{_fmt_brl(v)}</td>' for v in tot)
        + '</tr>'
    )
    st.markdown(
        f'<div style="overflow-x:auto;border-radius:8px;border:1px solid #2a3350;">'
        f'<table style="width:100%;border-collapse:collapse;">'
        f'<thead><tr>{cab}</tr></thead>'
        f'<tbody>{linhas}</tbody>'
        f'</table></div>',
        unsafe_allow_html=True,
    )


# ── Tabela HTML ───────────────────────────────────────────────────────────────

_COL_CFG = [
    ("DATA_DOCUMENTO",  "DATA MOV.",             "88px",  "center"),
    ("DOCUMENTO",       "DOCUMENTO",             "95px",  "left"),
    ("ACAO",            "CÓD / AÇÃO / HISTÓRICO","340px", "left"),
    ("_CREDITO",        "CRÉDITO (R$)",          "95px",  "right"),
    ("_DEBITO",         "DÉBITO (R$)",           "95px",  "right"),
    ("SALDO",           "SALDO (R$)",            "100px", "right"),
]


def _tabela_html(df: pd.DataFrame) -> None:
    df = df.copy()

    df["_CREDITO"] = df.apply(
        lambda r: r["VALOR"] if str(r.get("NATUREZA", "")) == "CREDITO" and pd.notna(r.get("VALOR")) else None,
        axis=1,
    )
    df["_DEBITO"] = df.apply(
        lambda r: abs(r["VALOR"]) if str(r.get("NATUREZA", "")) == "DEBITO" and pd.notna(r.get("VALOR")) else None,
        axis=1,
    )

    cabecalho = ""
    for _, cab, larg, ali in _COL_CFG:
        cabecalho += (
            f'<th style="padding:7px 8px;background:#1B3A6B;color:#fff;'
            f'font-weight:500;font-size:11px;white-space:nowrap;text-align:{ali};">{cab}</th>'
        )

    _TD_BASE  = "padding:6px 8px;border-bottom:1px solid #2a3350;vertical-align:middle;"
    _FG_LIGHT = "#e0e0e0"
    _FG_SALDO = "#a9d4f5"
    _BORDER_SALDO = "border-top:2px solid #1B3A6B;"

    linhas_html = ""
    for _, row in df.iterrows():
        tipo = _tipo_linha(row)
        if tipo == "saldo_ant":
            row_bg, fw, fg, extra_td = "transparent", "700", _FG_SALDO, _BORDER_SALDO
        elif tipo == "total_dia":
            row_bg, fw, fg, extra_td = "transparent", "700", _FG_SALDO, ""
        elif tipo == "total_mes":
            row_bg, fw, fg, extra_td = "transparent", "700", _FG_SALDO, _BORDER_SALDO
        else:
            row_bg, fw, fg, extra_td = "transparent", "400", _FG_LIGHT, ""

        cels = ""
        for col_name, _, larg, ali in _COL_CFG:
            val = row.get(col_name)
            td  = f'{_TD_BASE}{extra_td}background:{row_bg};font-weight:{fw};color:{fg};text-align:{ali};font-size:12px;'

            if col_name in ("SALDO", "_CREDITO", "_DEBITO"):
                cels += f'<td style="{td}white-space:nowrap;">{_fmt_brl(val)}</td>'

            elif col_name == "DATA_DOCUMENTO":
                cels += f'<td style="{td}white-space:nowrap;">{_fmt_data(val)}</td>'

            elif col_name == "DOCUMENTO":
                raw = str(val) if pd.notna(val) else ""
                cels += (f'<td style="{td}overflow:hidden;text-overflow:ellipsis;'
                         f'white-space:nowrap;" title="{raw}">{raw}</td>')

            elif col_name == "ACAO":
                if tipo == "saldo_ant":
                    cels += f'<td style="{td}">SALDO INICIAL</td>'
                elif tipo == "total_mes":
                    cels += f'<td style="{td}">SALDO FINAL</td>'
                elif tipo == "total_dia":
                    cels += f'<td style="{td}">SALDO TOTAL DO DIA</td>'
                else:
                    cod_v  = row.get("COD_ACAO")
                    hist_v = row.get("HISTORICO")
                    acao_s = str(val)        if pd.notna(val)    else ""
                    cod_s  = str(int(cod_v)) if pd.notna(cod_v)  else ""
                    hist_s = str(hist_v)     if pd.notna(hist_v) else ""
                    ln1 = f'{cod_s} - {acao_s}' if cod_s else acao_s
                    ln2 = (f'<div style="font-size:11px;color:#7aabdb;margin-top:2px;">'
                           f'Hist: {hist_s}</div>') if hist_s else ""
                    cels += (f'<td style="{td}">'
                             f'<div style="font-weight:600;color:{fg};white-space:nowrap;'
                             f'overflow:hidden;text-overflow:ellipsis;">{ln1}</div>'
                             f'{ln2}</td>')
            else:
                txt = str(val) if pd.notna(val) else ""
                cels += f'<td style="{td}white-space:nowrap;">{txt}</td>'

        linhas_html += f'<tr>{cels}</tr>'

    st.markdown(
        f"""<div style="overflow-x:auto;max-height:600px;overflow-y:auto;border-radius:8px;
        border:1px solid #2a3350;">
          <table style="width:100%;table-layout:fixed;border-collapse:collapse;">
            <colgroup>{"".join(f'<col style="width:{l};">' for _,_,l,_ in _COL_CFG)}</colgroup>
            <thead style="position:sticky;top:0;z-index:1;"><tr>{cabecalho}</tr></thead>
            <tbody>{linhas_html}</tbody>
          </table>
        </div>""",
        unsafe_allow_html=True,
    )


# ── Exportação Excel ──────────────────────────────────────────────────────────

def _exportar_excel(df: pd.DataFrame, dt_ini: date, dt_fim: date) -> bytes:
    df       = _limpar_texto_df(df)
    output   = BytesIO()
    _C_TITLE = "0D1C2E"
    _C_COL   = "1B3A6B"
    _C_SD    = "1B3A6B"
    _C_SM    = "0D1C2E"
    _C_SA    = "EBF2FC"
    _thin    = Side(style="thin", color="CCCCCC")

    _cols_excel = [
        ("COD_CONTA",       "Conta",        12, "center"),
        ("NOME_CONTA",      "Nome da Conta", 28, "left"),
        ("DATA_DOCUMENTO",  "Data",          12, "center"),
        ("DATA_PRORROGADA", "Vencto",        12, "center"),
        ("TIPO_DOCUMENTO",  "Tipo",           8, "center"),
        ("DOCUMENTO",       "Documento",     20, "left"),
        ("ACAO",            "Cód / Ação",    45, "left"),
        ("HISTORICO",       "Histórico",     30, "left"),
        ("CREDITO",         "Crédito",       16, "right"),
        ("DEBITO",          "Débito",        16, "right"),
        ("SALDO",           "Saldo",         16, "right"),
        ("NUM_LANCAMENTO",  "Nº Lanç.",      12, "center"),
    ]

    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        _chaves_xl = (
            df[["COD_PAD", "COD_CONTA", "BANCO"]]
            .drop_duplicates(subset=["COD_PAD", "COD_CONTA"])
            .dropna(subset=["COD_CONTA"])
            .values.tolist()
        ) if "COD_PAD" in df.columns else [(None, c, b) for c, b in df[["COD_CONTA","BANCO"]].drop_duplicates().values]

        # ── Pré-passo: filtra contas válidas e coleta dados para o Resumo ──────
        _ACAO_APLIC_XL   = "GERAL - Aplicação Financeira"
        _ACAO_RESGATE_XL = "GERAL - Resgate de Aplicação Financeira"
        emissao_str = f"Emissão:  {datetime.now().strftime('%d/%m/%Y  %H:%M:%S')}"
        _resumo_rows = []
        _valid_chaves = []
        for _pr_pad, _pr_cod, _pr_banco in _chaves_xl:
            _df_pr = (df[(df["COD_PAD"] == _pr_pad) & (df["COD_CONTA"] == _pr_cod)].copy()
                      if _pr_pad is not None else df[df["COD_CONTA"] == _pr_cod].copy())
            _lcts_pr = _df_pr[_df_pr["LINHA"] == "LANCAMENTO"] if "LINHA" in _df_pr.columns else _df_pr
            _sa_pr   = _df_pr.loc[_df_pr["LINHA"] == "SALDO ANTERIOR", "SALDO"] if "LINHA" in _df_pr.columns else pd.Series(dtype=float)
            if len(_lcts_pr) == 0 and (float(_sa_pr.iloc[0]) if not _sa_pr.empty else 0.0) == 0.0:
                continue
            _valid_chaves.append((_pr_pad, _pr_cod, _pr_banco))
            _mes_pr   = _df_pr.loc[_df_pr["ACAO"] == "SALDO TOTAL DO MES", "SALDO"] if "ACAO" in _df_pr.columns else pd.Series(dtype=float)
            _s_ant_pr = float(_sa_pr.iloc[0]) if not _sa_pr.empty else 0.0
            _s_fin_pr = float(_mes_pr.iloc[0]) if not _mes_pr.empty else 0.0
            _aplic_pr = float(abs(_lcts_pr.loc[_lcts_pr["ACAO"].str.strip() == _ACAO_APLIC_XL,  "VALOR"].sum())) if "ACAO" in _lcts_pr.columns else 0.0
            _resg_pr  = float(abs(_lcts_pr.loc[_lcts_pr["ACAO"].str.strip() == _ACAO_RESGATE_XL, "VALOR"].sum())) if "ACAO" in _lcts_pr.columns else 0.0
            _rnd_m    = _lcts_pr["ACAO"].str.contains(r"rendimento", case=False, na=False, regex=True) if "ACAO" in _lcts_pr.columns else pd.Series(False, index=_lcts_pr.index)
            _rend_pr  = float(_lcts_pr.loc[_rnd_m & (_lcts_pr["NATUREZA"] == "CREDITO"), "VALOR"].sum()) if "NATUREZA" in _lcts_pr.columns else 0.0
            _ii_pr    = _iof_irrf(_lcts_pr) if "ACAO" in _lcts_pr.columns else {"total": 0.0, "iof": 0.0, "irrf": 0.0}
            _nome_pr  = (str(_df_pr["NOME_CONTA"].dropna().unique()[0])
                         if "NOME_CONTA" in _df_pr.columns and len(_df_pr["NOME_CONTA"].dropna().unique()) else "")
            _resumo_rows.append((int(_pr_cod), _nome_pr, _pr_banco,
                                 _s_ant_pr, _aplic_pr, _resg_pr, _rend_pr, _ii_pr["total"], _ii_pr["iof"], _ii_pr["irrf"], _s_fin_pr))

        # ── Aba Resumo (só quando há mais de uma conta válida) ───────────────
        if len(_valid_chaves) > 1:
            _res_hdrs = ["Conta", "Nome da Conta", "Banco",
                         "Saldo Inicial", "Aplicações", "Resgates",
                         "Rendimentos", "Total IOF / IR", "IOF", "IRRF", "Saldo Final"]
            _res_wids = [10, 30, 22, 16, 16, 16, 16, 16, 14, 14, 16]
            _n_rc     = len(_res_hdrs)

            ws_r = writer.book.create_sheet(title="Resumo", index=0)
            writer.sheets["Resumo"] = ws_r

            def _rhdr(row, c1, c2, txt, bold=False, italic=False,
                      size=10, color="FFFFFF", align="left", bg=_C_TITLE):
                if c2 > c1:
                    ws_r.merge_cells(start_row=row, start_column=c1, end_row=row, end_column=c2)
                c = ws_r.cell(row, c1, txt)
                c.font      = Font(bold=bold, italic=italic, size=size, color=color)
                c.fill      = PatternFill("solid", fgColor=bg)
                c.alignment = Alignment(horizontal=align, vertical="center")

            _div_r = max(1, _n_rc - 2)
            _rhdr(1, 1,        _div_r, _label_org(df), bold=True, size=10, color="FFFFFF", align="left")
            _rhdr(1, _div_r+1, _n_rc,  emissao_str,    size=9,   color="C5D8C5", align="right")
            ws_r.row_dimensions[1].height = 18
            _rhdr(2, 1, _n_rc,
                  "EXTRATO DE MOVIMENTAÇÃO FINANCEIRA BANCÁRIA — RESUMO GERAL",
                  bold=True, size=13, color="FFFFFF", align="center")
            ws_r.row_dimensions[2].height = 24
            _rhdr(3, 1, _n_rc,
                  f"Período: {dt_ini.strftime('%d/%m/%Y')} a {dt_fim.strftime('%d/%m/%Y')}   |   {len(_valid_chaves)} contas",
                  italic=True, size=9, color="C5D8C5", align="left")
            ws_r.row_dimensions[3].height = 16
            ws_r.merge_cells(start_row=4, start_column=1, end_row=4, end_column=_n_rc)
            ws_r.cell(4, 1).fill = PatternFill("solid", fgColor=_C_TITLE)
            ws_r.row_dimensions[4].height = 4

            for ci, (cab, lrg) in enumerate(zip(_res_hdrs, _res_wids), 1):
                c = ws_r.cell(5, ci, cab)
                c.font      = Font(bold=True, size=10, color="FFFFFF")
                c.fill      = PatternFill("solid", fgColor=_C_COL)
                c.alignment = Alignment(
                    horizontal="center" if ci == 1 else "right" if ci > 3 else "left",
                    vertical="center", wrap_text=False)
                ws_r.column_dimensions[get_column_letter(ci)].width = lrg
            ws_r.row_dimensions[5].height = 18

            _tot_res = [0.0] * 8
            for ri_r, (cod_r, nome_r, banco_r, sa_r, ap_r, rg_r, rd_r, io_r, iofs_r, irrf_r, sf_r) in enumerate(_resumo_rows, start=6):
                _fill_r = PatternFill("solid", fgColor="F7F7F7" if ri_r % 2 == 1 else "FFFFFF")
                for ci, val in enumerate([cod_r, nome_r, banco_r, sa_r, ap_r, rg_r, rd_r, io_r, iofs_r, irrf_r, sf_r], 1):
                    c = ws_r.cell(ri_r, ci, val)
                    c.font      = Font(size=10, color="1A1A1A")
                    c.fill      = _fill_r
                    c.border    = Border(bottom=_thin)
                    c.alignment = Alignment(
                        horizontal="center" if ci == 1 else "right" if ci > 3 else "left",
                        vertical="center")
                    if ci > 3:
                        c.number_format = '#,##0.00'
                for ti, v in enumerate([sa_r, ap_r, rg_r, rd_r, io_r, iofs_r, irrf_r, sf_r]):
                    _tot_res[ti] += v

            ri_tot_r = len(_resumo_rows) + 6
            for ci, val in enumerate([" ", "TOTAL GERAL", " "] + _tot_res, 1):
                c = ws_r.cell(ri_tot_r, ci, val)
                c.fill      = PatternFill("solid", fgColor=_C_SA)
                c.border    = Border(top=Side(style="thin", color="BDD5EA"),
                                     bottom=Side(style="thin", color="BDD5EA"))
                c.alignment = Alignment(
                    horizontal="center" if ci == 1 else "right" if ci > 3 else "left",
                    vertical="center")
                if ci > 3:
                    c.font          = Font(bold=True, size=10, color="1B3A6B")
                    c.number_format = '#,##0.00'
                else:
                    c.font = Font(bold=True, size=10, color="0D1C2E")
            ws_r.freeze_panes = "A6"

        for _pad_xl, _cod_xl, banco in _valid_chaves:
            if _pad_xl is not None:
                df_b = df[(df["COD_PAD"] == _pad_xl) & (df["COD_CONTA"] == _cod_xl)].copy()
            else:
                df_b = df[df["COD_CONTA"] == _cod_xl].copy()
            _lcts_xl = df_b[df_b["LINHA"] == "LANCAMENTO"] if "LINHA" in df_b.columns else df_b
            _sa_xl   = df_b.loc[df_b["LINHA"] == "SALDO ANTERIOR", "SALDO"] if "LINHA" in df_b.columns else pd.Series(dtype=float)
            if len(_lcts_xl) == 0 and (float(_sa_xl.iloc[0]) if not _sa_xl.empty else 0.0) == 0.0:
                continue
            nome_conta_xl = ""
            if "NOME_CONTA" in df_b.columns:
                _nc = df_b["NOME_CONTA"].dropna().unique()
                if len(_nc):
                    nome_conta_xl = str(_nc[0])
            _aba_str = f"{int(_cod_xl)} - {nome_conta_xl}" if nome_conta_xl else f"{int(_cod_xl)} - {banco}"
            nome_aba = _nome_aba_seguro(_aba_str)

            df_b["CREDITO"] = df_b.apply(
                lambda r: r["VALOR"] if r.get("NATUREZA") == "CREDITO" and pd.notna(r.get("VALOR")) else None, axis=1
            )
            df_b["DEBITO"] = df_b.apply(
                lambda r: abs(r["VALOR"]) if r.get("NATUREZA") == "DEBITO" and pd.notna(r.get("VALOR")) else None, axis=1
            )
            for col in ("DATA_DOCUMENTO", "DATA_PRORROGADA"):
                if col in df_b.columns:
                    df_b[col] = df_b[col].apply(_fmt_data)

            colunas_presentes = [c for c, *_ in _cols_excel if c in df_b.columns]
            df_out = df_b[colunas_presentes]
            cabecalhos_out = [lbl for c, lbl, *_ in _cols_excel if c in df_b.columns]
            larguras_out   = [lrg for c, _, lrg, *_ in _cols_excel if c in df_b.columns]
            aligns_out     = [ali for c, _, _, ali in _cols_excel if c in df_b.columns]

            n_cols = len(colunas_presentes)
            # ── Pré-cálculo do resumo (cabeçalho) ────────────────────────────
            lcts_xl  = df_b[df_b["LINHA"] == "LANCAMENTO"] if "LINHA" in df_b.columns else df_b
            sa_xl    = df_b.loc[df_b["LINHA"] == "SALDO ANTERIOR", "SALDO"] if "LINHA" in df_b.columns else pd.Series(dtype=float)
            mes_xl   = df_b.loc[df_b["ACAO"] == "SALDO TOTAL DO MES", "SALDO"] if "ACAO" in df_b.columns else pd.Series(dtype=float)
            s_ant_xl = float(sa_xl.iloc[0]) if not sa_xl.empty else 0.0
            s_fin_xl = float(mes_xl.iloc[0]) if not mes_xl.empty else 0.0
            aplic_xl = float(abs(lcts_xl.loc[lcts_xl["ACAO"].str.strip() == _ACAO_APLIC_XL,  "VALOR"].sum())) if "ACAO" in lcts_xl.columns else 0.0
            resg_xl  = float(abs(lcts_xl.loc[lcts_xl["ACAO"].str.strip() == _ACAO_RESGATE_XL, "VALOR"].sum())) if "ACAO" in lcts_xl.columns else 0.0
            rend_xl_mask = lcts_xl["ACAO"].str.contains(r"rendimento", case=False, na=False, regex=True) if "ACAO" in lcts_xl.columns else pd.Series(False)
            rend_xl = float(lcts_xl.loc[rend_xl_mask & (lcts_xl["NATUREZA"] == "CREDITO"), "VALOR"].sum()) if "NATUREZA" in lcts_xl.columns else 0.0
            _ii_xl  = _iof_irrf(lcts_xl) if "ACAO" in lcts_xl.columns else {"total": 0.0, "iof": 0.0, "irrf": 0.0}
            iof_xl  = _ii_xl["total"]

            resumo_xl = [
                ("SALDO ANTERIOR", s_ant_xl), ("APLICAÇÕES",  aplic_xl), ("RESGATES",  resg_xl),
                ("SALDO FINAL",    s_fin_xl), ("RENDIMENTOS", rend_xl),
                (f"TOTAL IOF / IR\nIOF {_fmt_brl(_ii_xl['iof'], '0,00')}  -  IRRF {_fmt_brl(_ii_xl['irrf'], '0,00')}", iof_xl),
            ]

            contas_str = ", ".join(
                str(int(v)) for v in sorted(df_b["COD_CONTA"].dropna().unique())
            ) if "COD_CONTA" in df_b.columns else ""

            col_div = max(1, n_cols - 3)

            ws = writer.book.create_sheet(title=nome_aba)
            writer.sheets[nome_aba] = ws

            def _hdr(row, col_ini, col_fim, texto, bold=False, italic=False,
                     size=10, color="FFFFFF", align="left", bg=_C_TITLE):
                if col_fim > col_ini:
                    ws.merge_cells(start_row=row, start_column=col_ini,
                                   end_row=row, end_column=col_fim)
                c = ws.cell(row, col_ini, texto)
                c.font      = Font(bold=bold, italic=italic, size=size, color=color)
                c.fill      = PatternFill("solid", fgColor=bg)
                c.alignment = Alignment(horizontal=align, vertical="center")

            org_label_xl = _label_org(df_b)
            _hdr(1, 1,         col_div,  org_label_xl, bold=True,  size=10, color="FFFFFF", align="left")
            _hdr(1, col_div+1, n_cols,   emissao_str,  bold=False, size=9,  color="C5D8C5", align="right")
            ws.row_dimensions[1].height = 18

            _hdr(2, 1, n_cols, "EXTRATO DE MOVIMENTAÇÃO FINANCEIRA BANCÁRIA",
                 bold=True, size=13, color="FFFFFF", align="center")
            ws.row_dimensions[2].height = 24

            nome_conta_xl = ""
            if "NOME_CONTA" in df_b.columns:
                _ncs = df_b["NOME_CONTA"].dropna().unique()
                if len(_ncs):
                    nome_conta_xl = str(_ncs[0])

            _hdr(3, 1,         col_div,  f"Banco:  {banco}", bold=True, size=10, color="FFFFFF", align="left")
            _hdr(3, col_div+1, n_cols,   f"Código da Conta:  {contas_str}",
                 bold=True, size=10, color="FFFFFF", align="right")
            ws.row_dimensions[3].height = 18

            _hdr(4, 1, n_cols,
                 f"Filtros:  Período: {dt_ini.strftime('%d/%m/%Y')} a {dt_fim.strftime('%d/%m/%Y')}   |   Conta: {contas_str}   |   Nome: {nome_conta_xl}",
                 italic=True, size=9, color="C5D8C5", align="left")
            ws.row_dimensions[4].height = 16

            # ── Resumo no cabeçalho (linhas 5-6) ────────────────────────────
            _C_RES_BG  = "EBF2FC"
            _C_RES_LBL = "0D1C2E"
            _C_RES_VAL = "1B3A6B"
            pares_por_linha = 3
            col_por_par = max(2, n_cols // pares_por_linha)
            # linha do resumo com bloco de várias linhas (TOTAL IOF / IR): todos os blocos dela ficam alinhados no topo, na altura do título, como no card da tela
            _linhas_multi = {5 + (pi // pares_por_linha) for pi, (_l, _v) in enumerate(resumo_xl) if "\n" in str(_l)}
            for pi, (lbl, val) in enumerate(resumo_xl):
                linha_r   = 5 + (pi // pares_por_linha)
                col_ini_r = ((pi % pares_por_linha) * col_por_par) + 1
                col_mid   = col_ini_r + max(1, col_por_par // 2)
                col_fim_r = col_ini_r + col_por_par - 1
                if col_mid > col_ini_r:
                    ws.merge_cells(start_row=linha_r, start_column=col_ini_r,
                                   end_row=linha_r, end_column=col_mid - 1)
                cl = ws.cell(linha_r, col_ini_r, lbl)
                cl.font      = Font(bold=True, size=9, color=_C_RES_LBL)
                cl.fill      = PatternFill("solid", fgColor=_C_RES_BG)
                cl.alignment = Alignment(horizontal="left", vertical="top" if linha_r in _linhas_multi else "center", indent=1, wrap_text="\n" in str(lbl))
                cl.border    = Border(bottom=Side(style="thin", color="BDD5EA"),
                                      top=Side(style="thin", color="BDD5EA"))
                if col_fim_r >= col_mid:
                    ws.merge_cells(start_row=linha_r, start_column=col_mid,
                                   end_row=linha_r, end_column=col_fim_r)
                cv = ws.cell(linha_r, col_mid, val)
                cv.font          = Font(bold=True, size=9, color=_C_RES_VAL)
                cv.fill          = PatternFill("solid", fgColor=_C_RES_BG)
                cv.alignment     = Alignment(horizontal="right", vertical="top" if linha_r in _linhas_multi else "center")
                cv.number_format = '#,##0.00'
                cv.border        = Border(bottom=Side(style="thin", color="BDD5EA"),
                                          top=Side(style="thin", color="BDD5EA"))
                ws.row_dimensions[linha_r].height = max(ws.row_dimensions[linha_r].height or 16, 28 if "\n" in str(lbl) else 16)

            # ── Separador ────────────────────────────────────────────────────
            ws.merge_cells(start_row=7, start_column=1, end_row=7, end_column=n_cols)
            ws.cell(7, 1).fill = PatternFill("solid", fgColor=_C_TITLE)
            ws.row_dimensions[7].height = 4

            # ── Cabeçalho das colunas (linha 8) ──────────────────────────────
            for ci, (cab, lrg, ali) in enumerate(zip(cabecalhos_out, larguras_out, aligns_out), 1):
                c = ws.cell(8, ci, cab)
                c.font      = Font(bold=True, size=10, color="FFFFFF")
                c.fill      = PatternFill("solid", fgColor=_C_COL)
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=False)
                c.border    = Border(bottom=Side(style="thin", color="2E7D32"))
                ws.column_dimensions[get_column_letter(ci)].width = lrg
            ws.row_dimensions[8].height = 18

            # ── Dados (a partir da linha 9) ───────────────────────────────────
            linha_inicio_dados = 9
            colunas_moeda = {"CREDITO", "DEBITO", "SALDO"}
            for ri, (_, row) in enumerate(df_b.iterrows(), start=linha_inicio_dados):
                tipo = _tipo_linha(row)

                if tipo == "saldo_ant":
                    fill_cor, font_cor, negrito = _C_SA, "0D1C2E", True
                elif tipo == "total_dia":
                    fill_cor, font_cor, negrito = None, "0D1C2E", True
                elif tipo == "total_mes":
                    fill_cor, font_cor, negrito = _C_SA, "1B3A6B", True
                else:
                    fill_cor, font_cor, negrito = None, "1A1A1A", False

                for ci, (col_name, ali) in enumerate(zip(colunas_presentes, aligns_out), 1):
                    val = row.get(col_name)
                    cell = ws.cell(ri, ci)

                    # Rótulos especiais na coluna AÇÃO
                    if col_name == "ACAO":
                        if tipo == "saldo_ant":
                            cell.value = "SALDO INICIAL"
                        elif tipo == "total_mes":
                            cell.value = "SALDO FINAL"
                        else:
                            cod_v  = row.get("COD_ACAO")
                            acao_s = str(val)        if pd.notna(val)   else ""
                            cod_s  = str(int(cod_v)) if pd.notna(cod_v) else ""
                            cell.value = f"{cod_s} - {acao_s}" if cod_s else (acao_s or None)
                    elif col_name == "HISTORICO":
                        if tipo in ("saldo_ant", "total_mes", "total_dia"):
                            cell.value = None
                        else:
                            hist_v = row.get("HISTORICO")
                            cell.value = str(hist_v) if pd.notna(hist_v) else None
                    elif col_name in colunas_moeda and pd.notna(val):
                        cell.value = float(val)
                        cell.number_format = '#,##0.00'
                    elif col_name in colunas_moeda:
                        cell.value = " "
                    else:
                        cell.value = val if pd.notna(val) else " "

                    cell.font      = Font(bold=negrito, size=10, color=font_cor)
                    cell.alignment = Alignment(horizontal=ali, vertical="center")
                    if fill_cor:
                        cell.fill = PatternFill("solid", fgColor=fill_cor)
                    cell.border    = Border(bottom=_thin)

            ws.freeze_panes = "A9"
            ws.auto_filter.ref = f"A8:{get_column_letter(n_cols)}8"

    output.seek(0)
    return output.read()


# ── Exportação PDF (A4 retrato) ───────────────────────────────────────────────

class _NumeradoCanvas(rl_canvas.Canvas):
    """Canvas que escreve "Página X de N" no rodapé de cada página (N só é conhecido no fim, quando o PDF é salvo)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._estados = []

    def showPage(self):
        self._estados.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._estados)
        for estado in self._estados:
            self.__dict__.update(estado)
            self.setFont("Helvetica", 7)
            self.setFillColor(colors.HexColor("#666666"))
            self.drawRightString(self._pagesize[0] - 1.2 * cm, 0.8 * cm, f"Página {self._pageNumber} de {total}")
            super().showPage()
        super().save()


def _exportar_pdf(df: pd.DataFrame, dt_ini: date, dt_fim: date,
                  contas: list[int], usuario: str = "") -> bytes:
    df       = _limpar_texto_df(df)
    output   = BytesIO()
    LM = RM  = 1.2 * cm
    TM = BM  = 1.5 * cm
    PW, _PH  = A4                          # retrato: 595 x 842 pt
    usable_w = PW - LM - RM               # ≈ 18.6 cm

    # Mesmo esquema de cores do Excel (navy/azul escuro, sem verde)
    _NV   = colors.HexColor("#0D1C2E")   # navy muito escuro — fundo título / total mês
    _NV2  = colors.HexColor("#1B3A6B")   # azul profissional — cabeçalho colunas
    _SD   = colors.HexColor("#2C4A7C")   # azul médio — saldo total do dia
    _SA   = colors.HexColor("#D6E4F7")   # azul muito claro — saldo anterior
    _GY   = colors.HexColor("#F5F7FA")
    _WH   = colors.white
    _BK   = colors.HexColor("#1A1A1A")
    _GR   = colors.HexColor("#666666")
    _CC   = colors.HexColor("#CCCCCC")
    _DD   = colors.HexColor("#DDDDDD")
    _EE   = colors.HexColor("#EEEEEE")

    emissao_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    periodo_str = f"{dt_ini.strftime('%d/%m/%Y')} a {dt_fim.strftime('%d/%m/%Y')}"

    sty = getSampleStyleSheet()

    def _ps(name, size=8, bold=False, color=None, align=TA_LEFT):
        return ParagraphStyle(name, parent=sty["Normal"], fontSize=size,
                              fontName="Helvetica-Bold" if bold else "Helvetica",
                              textColor=color or _BK, alignment=align,
                              leading=size + 2)

    story = []

    chaves_raw_pdf = (
        df[["COD_PAD", "COD_CONTA", "BANCO"]]
        .drop_duplicates(subset=["COD_PAD", "COD_CONTA"])
        .dropna(subset=["COD_CONTA"])
        .values.tolist()
    ) if "COD_PAD" in df.columns else [(None, c, b) for c, b in df[["COD_CONTA","BANCO"]].drop_duplicates().values]

    # Filtra fantasmas antes de montar as páginas
    chaves = []
    for _pad_p, _cod_p, _banco_p in chaves_raw_pdf:
        _df_p = df[(df["COD_PAD"] == _pad_p) & (df["COD_CONTA"] == _cod_p)] if _pad_p is not None else df[df["COD_CONTA"] == _cod_p]
        _lp   = _df_p[_df_p["LINHA"] == "LANCAMENTO"] if "LINHA" in _df_p.columns else _df_p
        _sap  = _df_p.loc[_df_p["LINHA"] == "SALDO ANTERIOR", "SALDO"] if "LINHA" in _df_p.columns else pd.Series(dtype=float)
        if len(_lp) == 0 and (float(_sap.iloc[0]) if not _sap.empty else 0.0) == 0.0:
            continue
        chaves.append((_pad_p, _cod_p, _banco_p))

    for idx, (pad_val, cod_conta_raw, banco) in enumerate(chaves):
        if idx > 0:
            story.append(PageBreak())

        cod_conta = int(cod_conta_raw)
        if pad_val is not None:
            df_b = df[(df["COD_PAD"] == pad_val) & (df["COD_CONTA"] == cod_conta_raw)].copy()
        else:
            df_b = df[df["COD_CONTA"] == cod_conta_raw].copy()

        sa_row   = df_b[df_b["LINHA"] == "SALDO ANTERIOR"]
        mes_row  = df_b[df_b["ACAO"]  == "SALDO TOTAL DO MES"]
        lcts     = df_b[df_b["LINHA"] == "LANCAMENTO"]
        saldo_ant = float(sa_row["SALDO"].iloc[0]) if not sa_row.empty else 0.0
        saldo_fin = float(mes_row["SALDO"].iloc[0]) if not mes_row.empty else 0.0
        _ACAO_APLIC   = "GERAL - Aplicação Financeira"
        _ACAO_RESGATE = "GERAL - Resgate de Aplicação Financeira"
        _tp       = _totais_aplic_resg(lcts)
        tot_cred, tot_deb = _tp["aplic"], _tp["resg"]
        # Colunas Crédito/Débito do total do banco: cada total vai para o lado em que aparece na conta
        col_cred  = sum(v for v, lado in ((_tp["aplic"], _tp["lado_aplic"]), (_tp["resg"], _tp["lado_resg"])) if lado == "Crédito")
        col_deb   = sum(v for v, lado in ((_tp["aplic"], _tp["lado_aplic"]), (_tp["resg"], _tp["lado_resg"])) if lado == "Débito")
        rend_mask = lcts["ACAO"].str.contains(r"rendimento", case=False, na=False, regex=True)
        tot_rend  = float(lcts.loc[rend_mask & (lcts["NATUREZA"] == "CREDITO"), "VALOR"].sum())
        _ii       = _iof_irrf(lcts)                 # mesmo critério do card da tela: total, IOF (classe 277) e IRRF (o que sobra)
        tot_iof   = _ii["total"]

        # nome_conta para exibição
        nome_conta_val = ""
        if "NOME_CONTA" in df_b.columns:
            nomes = df_b["NOME_CONTA"].dropna().unique()
            if len(nomes):
                nome_conta_val = str(nomes[0])

        contas_str = ", ".join(str(c) for c in sorted(contas))

        # ── Cabeçalho ────────────────────────────────────────────────────────
        hdr_data = [[
            Paragraph(_label_org(df_b),
                      _ps("emp", 8, bold=True, color=colors.white)),
            Paragraph("EXTRATO DE MOVIMENTAÇÃO FINANCEIRA BANCÁRIA",
                      _ps("tit", 11, bold=True, color=colors.white, align=TA_CENTER)),
            Paragraph(f"Emissão: {emissao_str}",
                      _ps("emi", 7, color=colors.HexColor("#C5D8C5"), align=TA_RIGHT)),
        ]]
        hdr_tbl = Table(hdr_data, colWidths=[usable_w*0.32, usable_w*0.40, usable_w*0.28])
        hdr_tbl.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, -1), _NV),
            ("TOPPADDING",    (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING",   (0, 0), (-1, -1), 6),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 6),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(hdr_tbl)

        # ── Caixa de filtros ─────────────────────────────────────────────────
        filtros_data = [
            [
                Paragraph(f"<b>Banco:</b>  {banco}",              _ps("fb", 8)),
                Paragraph(f"<b>Código da Conta:</b>  {cod_conta}", _ps("fcc", 8)),
                Paragraph(f"<b>Período:</b>  {periodo_str}",       _ps("fp", 8)),
            ],
            [
                Paragraph(f"<b>Nome:</b>  {nome_conta_val}",       _ps("fn", 8)),
                "", "",
            ],
        ]
        filtros_tbl = Table(filtros_data,
                            colWidths=[usable_w*0.38, usable_w*0.32, usable_w*0.30])
        filtros_tbl.setStyle(TableStyle([
            ("BOX",           (0, 0), (-1, -1), 0.5, _CC),
            ("LINEBELOW",     (0, 0), (-1, 0),  0.3, _DD),
            ("BACKGROUND",    (0, 0), (-1, -1), colors.HexColor("#F9F9F9")),
            ("TOPPADDING",    (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING",   (0, 0), (-1, -1), 6),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 6),
            ("SPAN",          (0, 1), (2, 1)),
        ]))
        story.append(Spacer(1, 3))
        story.append(filtros_tbl)
        story.append(Spacer(1, 4))

        # ── Cabeçalho do banco ───────────────────────────────────────────────
        bh_data = [[
            Paragraph(f"<font color='white'><b>{banco}</b></font>",
                      _ps("bh1", 9, bold=True, color=_WH)),
            Paragraph(f"<font color='white'><b>Cód. {cod_conta}</b></font>",
                      _ps("bh2", 9, bold=True, color=_WH, align=TA_RIGHT)),
        ]]
        bh_tbl = Table(bh_data, colWidths=[usable_w*0.65, usable_w*0.35])
        bh_tbl.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, -1), _NV2),
            ("TOPPADDING",    (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING",   (0, 0), (-1, -1), 8),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(bh_tbl)

        # ── Resumo de saldos ─────────────────────────────────────────────────
        def _lbl(txt):
            return Paragraph(f"<b>{txt}</b>", _ps(f"lb_{txt[:4]}", 8, bold=True, color=_BK))

        def _val(txt):
            return Paragraph(f"<b>{txt}</b>",
                             _ps(f"vl_{txt[:4]}", 8, bold=True, color=_NV2, align=TA_RIGHT))

        w3 = usable_w / 6
        # Mesmo padrão do card da tela: 3 blocos por linha; na 2ª linha o TOTAL IOF / IR leva o detalhe "IOF x - IRRF y" numa 3ª linha pequena
        # (que atravessa o rótulo e o valor), e SALDO FINAL e RESGATES ficam no alto, na altura do título do total.
        _det = Paragraph(f"IOF <b>{_fmt_brl(_ii['iof'], '0,00')}</b>  -  IRRF <b>{_fmt_brl(_ii['irrf'], '0,00')}</b>",
                         _ps("det_iofir", 6.8, color=colors.HexColor("#4a5a78")))
        resumo_data = [[
            _lbl("SALDO ANTERIOR"), _val(_fmt_brl(saldo_ant)),
            _lbl("RENDIMENTOS"),    _val(_fmt_brl(tot_rend)),
            _lbl("APLICAÇÕES"),     _val(_fmt_brl(tot_cred)),
        ], [
            _lbl("SALDO FINAL"),    _val(_fmt_brl(saldo_fin)),
            _lbl("TOTAL IOF / IR"), _val(_fmt_brl(tot_iof)),
            _lbl("RESGATES"),       _val(_fmt_brl(tot_deb)),
        ], [
            "", "", _det, "", "", "",
        ]]
        resumo_tbl = Table(resumo_data, colWidths=[w3] * 6)
        resumo_tbl.setStyle(TableStyle([
            ("BOX",           (0, 0), (-1, -1), 0.5, _CC),
            ("LINEBELOW",     (0, 0), (-1, 0), 0.3, _DD),
            ("LINEBEFORE",    (2, 0), (2, -1), 0.3, _DD),
            ("LINEBEFORE",    (4, 0), (4, -1), 0.3, _DD),
            ("SPAN",          (0, 1), (0, 2)), ("SPAN", (1, 1), (1, 2)),
            ("SPAN",          (2, 2), (3, 2)),
            ("SPAN",          (4, 1), (4, 2)), ("SPAN", (5, 1), (5, 2)),
            ("VALIGN",        (0, 0), (-1, 0), "MIDDLE"),
            ("VALIGN",        (0, 1), (-1, -1), "TOP"),
            ("TOPPADDING",    (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 1),
            ("TOPPADDING",    (0, 2), (-1, 2), 0),
            ("BOTTOMPADDING", (0, 2), (-1, 2), 4),
            ("LEFTPADDING",   (0, 0), (-1, -1), 6),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 6),
        ]))
        story.append(resumo_tbl)
        story.append(Spacer(1, 5))

        # ── Tabela de lançamentos — padrão referência ERP ────────────────────
        # col: Data | Vencto | Documento | Ação/Histórico | Crédito | Débito | Saldo
        col_w = [
            1.9 * cm,   # Data
            1.9 * cm,   # Vencto
            1.8 * cm,   # Documento (reduzido)
            7.2 * cm,   # Ação / Histórico (ampliado)
            1.8 * cm,   # Crédito
            1.8 * cm,   # Débito
            2.0 * cm,   # Saldo
        ]  # total ≈ 18.4 cm (A4 retrato usável)

        cab = [
            "DATA MOV.", "VENCTO", "DOCUMENTO",
            "AÇÃO / HISTÓRICO", "CRÉDITO (R$)", "DÉBITO (R$)", "SALDO (R$)",
        ]

        # Corpo: SALDO ANTERIOR + LANCAMENTOS + SALDO TOTAL DO DIA (em ordem)
        df_body = df_b[df_b["ACAO"] != "SALDO TOTAL DO MES"].copy()

        table_data = [cab]
        row_styles: list[tuple] = [
            ("BACKGROUND",    (0, 0), (-1, 0),  _NV2),
            ("FONTNAME",      (0, 0), (-1, 0),  "Helvetica-Bold"),
            ("FONTSIZE",      (0, 0), (-1, 0),  7),
            ("TEXTCOLOR",     (0, 0), (-1, 0),  _WH),
            ("ALIGN",         (0, 0), (1, 0),   "CENTER"),
            ("ALIGN",         (4, 0), (-1, 0),  "RIGHT"),
            ("FONTSIZE",      (0, 1), (-1, -1), 7),
            ("TOPPADDING",    (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ("LEFTPADDING",   (0, 0), (-1, -1), 3),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 3),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [_WH, _GY]),
            ("LINEBELOW",     (0, 0), (-1, -1), 0.3, _DD),
            ("ALIGN",         (0, 1), (1, -1),  "CENTER"),
            ("ALIGN",         (4, 1), (-1, -1), "RIGHT"),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
            ("WORDWRAP",      (2, 1), (3, -1),  True),
        ]

        # estilos de parágrafo usados nas células
        _pc  = _ps("pc",  7, color=_BK)
        _pcb = _ps("pcb", 7, bold=True, color=_NV)
        _pcd = _ps("pcd", 7, bold=True, color=colors.white)
        _pcr = _ps("pcr", 7, color=_BK,         align=TA_RIGHT)
        _pcbr= _ps("pcbr",7, bold=True, color=_NV, align=TA_RIGHT)
        _pcdr= _ps("pcdr",7, bold=True, color=colors.white, align=TA_RIGHT)

        for ri, (_, row) in enumerate(df_body.iterrows(), start=1):
            tipo = _tipo_linha(row)
            natureza  = _s(row.get("NATUREZA"))
            valor     = row.get("VALOR")
            saldo     = row.get("SALDO")
            cod_c_val = row.get("COD_CONTA")
            nome_c    = _s(row.get("NOME_CONTA"))
            data_str  = _fmt_data(row.get("DATA_DOCUMENTO"))
            doc_str   = _s(row.get("DOCUMENTO"))
            if tipo == "saldo_ant":
                acao_str = "SALDO INICIAL"
            else:
                _cod_v  = row.get("COD_ACAO")
                _hist_v = row.get("HISTORICO")
                _acao_s = _s(row.get("ACAO"))
                _cod_s  = str(int(_cod_v)) if pd.notna(_cod_v) else ""
                _hist_s = _s(_hist_v)
                ln1 = f"{_cod_s} - {_acao_s}" if _cod_s else _acao_s
                ln2 = f"<br/><font size='6' color='#4a7ab5'>Hist: {_hist_s}</font>" if _hist_s else ""
                acao_str = ln1 + ln2
            conta_str = str(int(cod_c_val)) if pd.notna(cod_c_val) else ""

            if tipo == "saldo_ant":
                cr_txt = db_txt = ""
                saldo_txt = _fmt_brl(saldo) if pd.notna(saldo) else ""
                row_styles += [
                    ("BACKGROUND",  (0, ri), (-1, ri), _SA),
                ]
                p_nome = Paragraph(nome_c,  _pcb)
                p_acao = Paragraph(acao_str, _pcb)
                p_saldo= Paragraph(saldo_txt,_pcbr)
            elif tipo == "total_dia":
                cr_txt = db_txt = ""
                saldo_txt = _fmt_brl(saldo) if pd.notna(saldo) else ""
                # Linha em negrito, sem fundo colorido
                row_styles += [
                    ("FONTNAME",    (0, ri), (-1, ri), "Helvetica-Bold"),
                ]
                p_nome = Paragraph(nome_c,  _pcb)
                p_acao = Paragraph(acao_str, _pcb)
                p_saldo= Paragraph(saldo_txt, _pcbr)
            else:
                if natureza == "CREDITO":
                    cr_txt = _fmt_brl(float(valor)) if pd.notna(valor) else ""
                    db_txt = ""
                elif natureza == "DEBITO":
                    cr_txt = ""
                    db_txt = _fmt_brl(abs(float(valor))) if pd.notna(valor) else ""
                else:
                    cr_txt = db_txt = ""
                saldo_txt = _fmt_brl(saldo) if pd.notna(saldo) else ""
                p_nome = Paragraph(nome_c,  _pc)
                p_acao = Paragraph(acao_str, _pc)
                p_saldo= saldo_txt

            vencto_str = _fmt_data(row.get("DATA_PRORROGADA"))
            _ps_doc = _ps(f"doc{ri}", 6, color=_BK)
            p_doc = Paragraph(doc_str, _ps_doc)
            table_data.append([
                data_str,
                vencto_str,
                p_doc,
                p_acao,
                cr_txt,
                db_txt,
                p_saldo,
            ])

        # Linha de total acumulado
        tot_ri = len(table_data)
        table_data.append([
            "", "", "",
            Paragraph("<b>TOTAL ACUMULADO DO BANCO:</b>",
                      _ps("tot1", 7, bold=True, color=_BK, align=TA_RIGHT)),
            Paragraph(f"<b>{_fmt_brl(col_cred)}</b>",
                      _ps("tot2", 7, bold=True, color=_BK, align=TA_RIGHT)),
            Paragraph(f"<b>{_fmt_brl(col_deb)}</b>",
                      _ps("tot3", 7, bold=True, color=_BK, align=TA_RIGHT)),
            Paragraph(f"<b>{_fmt_brl(saldo_fin)}</b>",
                      _ps("tot4", 7, bold=True, color=_BK, align=TA_RIGHT)),
        ])
        row_styles += [
            ("BACKGROUND", (0, tot_ri), (-1, tot_ri), _EE),
            ("LINEABOVE",  (0, tot_ri), (-1, tot_ri), 0.8, colors.HexColor("#999999")),
        ]

        tbl = Table(table_data, colWidths=col_w, repeatRows=1)
        tbl.setStyle(TableStyle(row_styles))
        story.append(tbl)
        story.append(Spacer(1, 8))

        story.append(Paragraph(
            f"Período: {dt_ini.strftime('%d/%m/%Y')} a {dt_fim.strftime('%d/%m/%Y')}",
            ParagraphStyle("ft", parent=sty["Normal"], fontSize=6,
                           fontName="Courier", textColor=_GR),
        ))

    # Parâmetros selecionados: usuário que gerou e de onde vem o relatório (no final do documento)
    # O PDF é gerado no clique do botão, fora da execução da página: o usuário vem de quem montou a tela
    _usuario = str(usuario or st.session_state.get("username", "") or "-")
    try:
        _servidor = socket.gethostname()
    except OSError:
        _servidor = ""
    _origem = "BI Financeiro DEMO" + (f" · servidor {_servidor}" if _servidor else "")
    _p_lbl = _ps("par_l", 8, bold=True, color=_BK)
    _p_val = _ps("par_v", 8, color=_BK)
    _par = Table(
        [[Paragraph("Parâmetros selecionados:", _p_lbl), "", ""],
         [Paragraph("Usuário:", _p_lbl), Paragraph(_usuario, _p_val), ""],
         [Paragraph("Origem:", _p_lbl), Paragraph(_origem, _p_val), ""]],
        colWidths=[2.2 * cm, usable_w - 2.2 * cm - 0.01 * cm, 0.01 * cm],
    )
    _par.setStyle(TableStyle([
        ("SPAN", (0, 0), (-1, 0)),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#999999")),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(Spacer(1, 12))
    story.append(KeepTogether([
        _par, Spacer(1, 4),
        Paragraph("Extrato de Movimentação Financeira Bancária", ParagraphStyle(
            "par_f", parent=sty["Normal"], fontSize=7, fontName="Helvetica-Oblique", textColor=_GR)),
    ]))

    doc = SimpleDocTemplate(
        output,
        pagesize=A4,                       # retrato
        leftMargin=LM, rightMargin=RM,
        topMargin=TM,  bottomMargin=BM,
    )
    doc.build(story, canvasmaker=_NumeradoCanvas)
    output.seek(0)
    return output.read()


# ── Render principal ──────────────────────────────────────────────────────────

def render() -> None:
    _col_t, _col_at = st.columns([8, 1])
    with _col_t:
        st.title("Extrato de Movimentação Financeira Bancária")
    with _col_at:
        st.markdown("<div style='margin-top:1.05rem'></div>", unsafe_allow_html=True)
        # Callback (e não st.rerun no meio da página): os filtros da barra lateral não podem ser esquecidos. Atualizar
        # consulta de novo o banco com o período e as contas do último Gerar.
        st.button("🔄 Atualizar", key="rmf_atualizar", use_container_width=True, on_click=_atualizar_dados)

    hoje = date.today()
    primeiro_mes = hoje.replace(day=1)

    with st.sidebar:
        st.caption("Movimentação Financeira")

        col_ini, col_fim = st.columns(2)
        with col_ini:
            dt_ini = st.date_input("Data Inicial", value=primeiro_mes,
                                   key="rmf_dt_ini", format="DD/MM/YYYY")
        with col_fim:
            dt_fim = st.date_input("Data Final", value=hoje,
                                   key="rmf_dt_fim", format="DD/MM/YYYY")

        contas_raw = st.text_area(
            "Contas (uma por linha ou separadas por vírgula)",
            placeholder="Ex: 115\n22072\n39082",
            key="rmf_contas",
            height=90,
        )

        gerar = st.button("Gerar Relatório", use_container_width=True,
                          key="rmf_gerar", type="primary")
        aviso_filtros = st.empty()   # preenchido abaixo, depois de saber se o Gerar acabou de ser clicado

    # Depois do primeiro Gerar, o relatório acompanha o filtro: mudou data ou conta, consulta de novo sozinho.
    _contas_filtro = _parse_contas(contas_raw)
    _mudou = (st.session_state.get("_rmf_gerou") and _contas_filtro and dt_ini <= dt_fim
              and ((dt_ini, dt_fim) != st.session_state.get("_rmf_periodo")
                   or sorted(_contas_filtro) != sorted(st.session_state.get("_rmf_contas", []))))
    if gerar or _mudou:
        contas_list = _contas_filtro
        if not contas_list:
            st.sidebar.error("Informe ao menos um número de conta.")
        else:
            st.session_state["_rmf_gerou"]  = True
            st.session_state["_rmf_contas"] = contas_list
            st.session_state["_rmf_periodo"] = (dt_ini, dt_fim)
            st.session_state.pop("_rmf_df", None)

    if not st.session_state.get("_rmf_gerou"):
        st.info("Preencha as contas e o período na barra lateral e clique em **Gerar Relatório**.")
        return

    _contas = st.session_state.get("_rmf_contas", [])
    # O relatório na tela é o do último Gerar: período e contas ficam guardados e não acompanham a barra lateral
    dt_ini_g, dt_fim_g = st.session_state.get("_rmf_periodo", (dt_ini, dt_fim))

    if "_rmf_df" not in st.session_state:
        with st.spinner("Consultando Oracle…"):
            try:
                df = _carregar_dados(dt_ini=dt_ini_g, dt_fim=dt_fim_g, contas=_contas)
                st.session_state["_rmf_df"] = df
            except Exception as exc:
                st.error(f"Erro ao consultar Oracle: {exc}")
                st.session_state.pop("_rmf_gerou", None)
                return

    df: pd.DataFrame = st.session_state["_rmf_df"]

    # Aviso na barra lateral, logo abaixo do botão: filtros mudaram depois do último Gerar
    if (dt_ini, dt_fim) != (dt_ini_g, dt_fim_g) or sorted(_parse_contas(contas_raw)) != sorted(_contas):
        aviso_filtros.warning("Filtros alterados. Clique em **Gerar Relatório** para atualizar.")
    _periodo_txt = f"{dt_ini_g:%d/%m/%Y} a {dt_fim_g:%d/%m/%Y}"

    if df.empty:
        st.warning("Nenhum dado encontrado para os filtros selecionados.")
        return

    # ── Agrupa contas válidas ─────────────────────────────────────────────────
    chaves_raw = (
        df[["COD_PAD", "COD_CONTA", "BANCO", "NOME_CONTA"]]
        .drop_duplicates(subset=["COD_PAD", "COD_CONTA"])
        .dropna(subset=["COD_CONTA"])
        .values.tolist()
    ) if "COD_PAD" in df.columns else []

    chaves_tbl = []
    for _pad, _c, _b, _nome in chaves_raw:
        _df_chk = df[(df["COD_PAD"] == _pad) & (df["COD_CONTA"] == _c)]
        _lcts   = _df_chk[_df_chk["LINHA"] == "LANCAMENTO"] if "LINHA" in _df_chk.columns else _df_chk
        _sa_chk = _df_chk.loc[_df_chk["LINHA"] == "SALDO ANTERIOR", "SALDO"] if "LINHA" in _df_chk.columns else pd.Series(dtype=float)
        _s_ant  = float(_sa_chk.iloc[0]) if not _sa_chk.empty else 0.0
        if len(_lcts) == 0 and _s_ant == 0.0:
            continue
        _label = str(_nome) if pd.notna(_nome) and str(_nome).strip() else str(_b)
        chaves_tbl.append((_pad, _c, _label))

    # Conta com saldo anterior negativo (cheques pendentes, resíduo antigo): o saldo anterior é exibido como 0,00 e o
    # mesmo valor é somado a todos os saldos da conta (lançamentos, total do dia/mês, saldo final), para a coluna
    # continuar coerente (tela, Excel e PDF). Só a exibição: créditos, débitos e o dado do Mega não mudam.
    if "LINHA" in df.columns:
        df = df.copy()
        _ajuste = (df[df["LINHA"] == "SALDO ANTERIOR"].groupby(["COD_PAD", "COD_CONTA"])["SALDO"].first()
                   .clip(upper=0.0).rsub(0.0))                       # = -saldo anterior, só quando negativo
        _ajuste = _ajuste[_ajuste > 0]
        for (_p, _c), _v in _ajuste.items():
            _m = (df["COD_PAD"] == _p) & (df["COD_CONTA"] == _c)
            df.loc[_m, "SALDO"] = df.loc[_m, "SALDO"] + _v

    # ── Botões de exportação ──────────────────────────────────────────────────
    _ini_fmt = dt_ini_g.strftime('%d-%m-%y')
    _fim_fmt = dt_fim_g.strftime('%d-%m-%y')
    if len(_contas) == 1:
        _cod = _contas[0]
        _nome_c = ""
        if "NOME_CONTA" in df.columns:
            _nomes = df["NOME_CONTA"].dropna().unique()
            if len(_nomes):
                _nome_c = str(_nomes[0])
        _sfx_nome = f"{_cod} - {_nome_c}" if _nome_c else str(_cod)
    else:
        _sfx_nome = "Contas " + ", ".join(str(c) for c in sorted(_contas))
    _sfx_nome = _sfx_nome.translate(str.maketrans('/\\:*?"<>|', '         ')).strip()
    base_nome = f"{_sfx_nome} - {_ini_fmt} a {_fim_fmt}"

    usuario_logado = str(st.session_state.get("username", "") or "")

    def _botoes_exportar(sufixo: str) -> None:
        """Excel e PDF (do relatório inteiro) logo abaixo do resumo. Só são gerados quando o botão é clicado
        (com muitas linhas levam dezenas de segundos); a chave leva o sufixo da aba para não repetir entre abas."""
        col_xl, col_pdf, col_mega, _ = st.columns([1, 1.1, 1.1, 3.8])
        with col_xl:
            botao_exportar_excel(
                lambda: _exportar_excel(df, dt_ini=dt_ini_g, dt_fim=dt_fim_g),
                file_name=f"{base_nome}.xlsx",
                key=f"rmf_excel_{sufixo}",
                use_container_width=True,
            )
        with col_pdf:
            st.download_button(
                label="Relatório PDF",
                data=lambda: _exportar_pdf(df, dt_ini=dt_ini_g, dt_fim=dt_fim_g, contas=_contas, usuario=usuario_logado),
                file_name=f"{base_nome}.pdf",
                mime="application/pdf",
                icon=":material/picture_as_pdf:",
                key=f"rmf_pdf_{sufixo}",
                use_container_width=True,
            )
        with col_mega:
            st.download_button(
                label="Relatório MEGA",
                data=lambda: _exportar_pdf_mega(df, dt_ini=dt_ini_g, dt_fim=dt_fim_g, usuario=usuario_logado, com_resumo=True),
                file_name=f"{base_nome} MEGA.pdf",
                mime="application/pdf",
                icon=":material/description:",
                key=f"rmf_mega_{sufixo}",
                use_container_width=True,
                help="PDF no layout do relatório Extrato Movimentação Conta do Mega, com o resumo da conta (saldo anterior e final, rendimentos, aplicações, resgates e IOF/IRRF) e a conta contábil no topo da primeira página.",
            )

    # ── Painel de contas ─────────────────────────────────────────────────────
    if len(chaves_tbl) > 1:
        tab_labels = ["Resumo"] + [f"{int(c)} — {lbl[:20]}…" if len(lbl) > 20 else f"{int(c)} — {lbl}" for _, c, lbl in chaves_tbl]
        st.markdown(
            "<style>"
            ".stTabs [data-baseweb='tab-list']{"
            "overflow-x:auto;overflow-y:hidden;flex-wrap:nowrap;"
            "scrollbar-width:thin;scrollbar-color:#1B3A6B transparent;}"
            ".stTabs [data-baseweb='tab-list']::-webkit-scrollbar{height:4px;}"
            ".stTabs [data-baseweb='tab-list']::-webkit-scrollbar-thumb{background:#1B3A6B;border-radius:2px;}"
            "</style>",
            unsafe_allow_html=True,
        )
        abas = st.tabs(tab_labels)
        with abas[0]:
            _botoes_exportar("resumo")
            st.markdown(_titulo_org_html(df), unsafe_allow_html=True)
            _tabela_resumo_html(chaves_tbl, df)
        for aba, (_pad, _c, lbl) in zip(abas[1:], chaves_tbl):
            with aba:
                _df_b = df[(df["COD_PAD"] == _pad) & (df["COD_CONTA"] == _c)]
                _cards_conta(_df_b, _periodo_txt)
                _botoes_exportar(f"c{int(_pad)}_{int(_c)}")   # a mesma conta pode existir em dois PADs (DEMO e EMPRESA B)
                _tabela_html(_df_b)
    elif chaves_tbl:
        _pad0, _c0, _ = chaves_tbl[0]
        _df_b0 = df[(df["COD_PAD"] == _pad0) & (df["COD_CONTA"] == _c0)]
        _cards_conta(_df_b0, _periodo_txt)
        _botoes_exportar("unica")
        _tabela_html(_df_b0)
    else:
        _botoes_exportar("geral")
        _tabela_html(df)


# ── Demonstração: dados fictícios no lugar da consulta ao banco ──────────────────────────────────────────────
from services.extrato_demo import carregar_uma_conta as _carregar_uma_conta, dados_conta as _dados_conta, conta_contabil as _conta_contabil  # noqa: E402
