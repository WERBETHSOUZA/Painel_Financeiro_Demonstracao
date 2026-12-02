"""
views/inconsistencias_historico.py
==================================
Histórico das Inconsistências de Lançamentos (só o administrador padrão): resumo do mês (em aberto, resolvidos, tempo para corrigir), por regra e por
solicitante, e a lista de todos os erros do mês com a situação de cada um. Os dados vêm de services/inconsistencias_historico.py.
"""
import calendar
import datetime
from html import escape

import pandas as pd
import streamlit as st

from components.buttons import botao_exportar_excel
from components.cards import card_html, render_cards_row
from services import inconsistencias_historico as hist
from utils.exporters import exportar_excel
from views.inconsistencias import _cores, _html_card, _inteiros_sem_decimal, _nome_curto

_MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _rotulo_mes(m: str) -> str:
    return f"{_MESES[int(m[5:7]) - 1].capitalize()}/{m[:4]}"


def _meses_disponiveis() -> list:
    hoje = datetime.date.today()
    atual = f"{hoje:%Y-%m}"
    achados = {p.stem for p in hist.PASTA.glob("????-??.json")} if hist.PASTA.exists() else set()
    return sorted(achados | {atual}, reverse=True)


def _barras_regra(d: pd.DataFrame, cores: dict) -> str:
    por = d.assign(_r=d["CATEGORIA_ERRO"].str.split(r"\s*\|\s*")).explode("_r")
    tot = por.groupby("_r").size().sort_values(ascending=False)
    abertos = por[por["SITUACAO"] == "Aberto"].groupby("_r").size()
    maior = int(tot.max()) if len(tot) else 1
    linhas = ""
    for regra, n in tot.items():
        ab = int(abertos.get(regra, 0))
        linhas += (f'<div style="display:grid;grid-template-columns:150px 1fr 90px;gap:8px;align-items:center;font-size:12px;color:#aab0c0;margin-bottom:6px">'
                   f'<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{escape(_nome_curto(regra))}</span>'
                   f'<div style="background:#2a2a3a;border-radius:3px;height:8px"><div style="width:{100 * int(n) / maior:.0f}%;background:{cores[regra][0]};height:8px;border-radius:3px"></div></div>'
                   f'<span style="text-align:right">{int(n)}' + (f' · <span style="color:#f3a3a2">{ab} ab.</span>' if ab else ' · <span style="color:#6fd69a">0 ab.</span>') + '</span></div>')
    return f'<div style="background:#1e1e2e;border-radius:10px;padding:10px 14px;height:100%;box-sizing:border-box"><div style="color:#e0e0e0;font-size:13px;font-weight:600;margin-bottom:8px">Por regra</div>{linhas}</div>'


def _tabela_solicitante(d: pd.DataFrame) -> str:
    g = d.assign(_ab=(d["SITUACAO"] == "Aberto").astype(int)).groupby(d["SOLICITANTE"].fillna("—"))
    resumo = pd.DataFrame({"erros": g.size(), "abertos": g["_ab"].sum(),
                           "media": g.apply(lambda x: x.loc[x["SITUACAO"] == "Corrigido", "DIAS_ABERTO"].mean(), include_groups=False)}).sort_values(["erros", "abertos"], ascending=False)
    cab = ('<div style="display:grid;grid-template-columns:1fr 50px 60px 70px;gap:8px;font-size:11px;color:#8892a4;border-bottom:1px solid #2a2a3a;padding-bottom:3px">'
           '<span>Solicitante</span><span style="text-align:right">Erros</span><span style="text-align:right">Abertos</span><span style="text-align:right" title="Média de dias dos corrigidos">Média</span></div>')
    linhas = "".join(
        f'<div style="display:grid;grid-template-columns:1fr 50px 60px 70px;gap:8px;font-size:12px;color:#c9d1e3;padding:4px 0">'
        f'<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{escape(str(nome))}</span><span style="text-align:right">{int(r.erros)}</span>'
        f'<span style="text-align:right;color:{"#f3a3a2" if r.abertos else "#6fd69a"}">{int(r.abertos)}</span>'
        f'<span style="text-align:right">{"—" if pd.isna(r.media) else f"{r.media:.1f}".replace(".", ",") + "d"}</span></div>'
        for nome, r in resumo.iterrows())
    return (f'<div style="background:#1e1e2e;border-radius:10px;padding:10px 14px;height:100%;box-sizing:border-box"><div style="color:#e0e0e0;font-size:13px;font-weight:600;margin-bottom:8px">Por solicitante</div>'
            f'{cab}<div style="max-height:150px;overflow-y:auto">{linhas}</div></div>')


def render(carregar_erros, voltar) -> None:
    c_t, c_v = st.columns([6, 1.2], vertical_alignment="center")
    with c_t:
        st.title("Histórico das Inconsistências")
    with c_v:
        st.button("Voltar", icon=":material/arrow_back:", key="ihist_voltar", on_click=voltar, width="stretch")
    st.caption("Todos os erros que a consulta já encontrou no mês, em aberto e resolvidos (resolvido = o erro sumiu do Mega). O registro é feito uma vez por dia; o histórico começa em 27/11/2026.")

    meses = _meses_disponiveis()
    mes = st.segmented_control("Mês", meses, default=meses[0], key="ihist_mes", format_func=_rotulo_mes) or meses[0]
    ano, m = int(mes[:4]), int(mes[5:7])
    ini, fim = datetime.date(ano, m, 1), datetime.date(ano, m, calendar.monthrange(ano, m)[1])

    vivo = carregar_erros(ini.strftime("%d/%m/%Y"), fim.strftime("%d/%m/%Y"))
    if vivo is None or "NUM_LANCTO" not in vivo.columns:
        st.warning("Não foi possível consultar as inconsistências agora; sem a consulta não dá para saber o que foi corrigido. Use Atualizar na tela de Inconsistências e tente de novo.")
        return
    d = hist.combinar(vivo, ini, fim)
    if d.empty:
        st.info(f"Nenhum erro registrado em {_rotulo_mes(mes)}.")
        return
    d = _inteiros_sem_decimal(d)

    abertos, corrigidos = int((d["SITUACAO"] == "Aberto").sum()), int((d["SITUACAO"] == "Corrigido").sum())
    media = d.loc[d["SITUACAO"] == "Corrigido", "DIAS_ABERTO"].mean()
    _c = dict(altura="84px", tamanho_valor="22px", padding="10px 16px", largura="100%")
    render_cards_row([
        card_html("Erros no mês", str(len(d)), _rotulo_mes(mes), cor_borda="#378ADD", **_c),
        card_html("Em aberto agora", str(abertos), "ainda sem correção", cor_borda="#E24B4A", **_c),
        card_html("Resolvidos", str(corrigidos), f"{100 * corrigidos / len(d):.0f}% dos erros".replace(".", ","), cor_borda="#22c55e", **_c),
        card_html("Tempo médio para resolver", "—" if pd.isna(media) else f"{media:.1f}".replace(".", ",") + " dia(s)", "entre ver o erro e resolver", cor_borda="#f5c070", **_c),
    ], distribuir_igual=True)           # quatro cards do mesmo tamanho, ocupando a largura toda
    regras = sorted({r.strip() for x in d["CATEGORIA_ERRO"] for r in str(x).split("|") if r.strip()})
    cores = _cores(regras)
    st.html('<div style="display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:12px;align-items:stretch;margin:14px 0 6px">'      # mesma altura nos dois blocos
            f'{_barras_regra(d, cores)}{_tabela_solicitante(d)}</div>')

    c_s, _ = st.columns([2, 3])
    sit = c_s.segmented_control("Situação", ["Todos", "Em aberto", "Resolvidos"], default="Todos", key="ihist_sit") or "Todos"
    lista = d if sit == "Todos" else d[d["SITUACAO"] == {"Em aberto": "Aberto", "Resolvidos": "Corrigido"}[sit]]
    st.html(_html_card(lista, cores, ini, fim, "CATEGORIA_ERRO", ocultar=bool(st.session_state.get("cr_ocultar", False))))
    botao_exportar_excel(lambda: exportar_excel(lista, "HISTORICO_INCONSISTENCIAS"), f"Historico_Inconsistencias_{mes}.xlsx", key="ihist_excel", label="Excel")
