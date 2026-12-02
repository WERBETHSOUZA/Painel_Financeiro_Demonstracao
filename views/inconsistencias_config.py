"""
views/inconsistencias_config.py
===============================
Tela do administrador: regras de Inconsistências de Lançamentos. O agente é incluído à mão pelo código ou nome e entra SEM REGRA (juros 270 e baixa 116, igual ao padrão);
a configuração (classe de juros, baixas aceitas, observação) é feita dentro do agente. A regra padrão (5 regras e os agentes do plano de contas, grupo Empréstimos do Mega)
fica recolhida só para consulta. Também inclui APs do mês. Grava em config/inconsistencias_config.json (services/inconsistencias_config.py).
"""
from datetime import date, datetime

import pandas as pd
import streamlit as st

from services import inconsistencias_config as cfg
from services.data_service import buscar_agentes, carregar_agentes_emprestimo

_PADRAO = [
    ("Contas a Pagar", "Lançamento 437 (Gastos Corporativos, ND)", "—", "439", "A baixa é sempre pela ação 439, nas duas pernas (fornecedor e banco)."),
    ("Contas a Receber", "Lançamento 435 (Provisão Gastos Corporativos, ND)", "—", "434", "A baixa financeira é sempre pela ação 434, e não pela 944."),
    ("Contas a Pagar", "Demais lançamentos (agente sem exceção)", "270", "116", "Padrão de todo agente fora do grupo Empréstimos."),
    ("Contas a Receber", "Demais lançamentos", "—", "944", "Baixa normal do Contas a Receber."),
    ("Contas a Pagar", "Nome com Empresa A, Empresa B ou Parcelamento", "271", "116", "Exceção por nome (Empresa A, Empresa B, PARCELAMENTO DE IMPOSTO...)."),
    ("Contas a Pagar", "Agentes 4201 (CONTRATO PPE - CONTROLE) e 4202 (CONTRATO ACC - CONTROLE)", "271", "116",
     "Juros s/ financiamento só no lançamento; na movimentação a classe 271 é erro. A baixa é a 116 normal."),
]


def _fmt_baixas(b) -> str:
    return " / ".join(str(x) for x in b)


def _sem_regra(e: dict) -> bool:
    """Sem regra = igual ao padrão de todo agente (juros 270 e baixa 116)."""
    return e["juros"] == "270" and e["baixas"] == [116]


def _linhas_padrao(mega: pd.DataFrame) -> pd.DataFrame:
    linhas = [{"Tipo": "Regra", "Código": "", "Nome / regra": f"{a} · {r}", "Juros": j, "Baixas": b, "Observação": o} for a, r, j, b, o in _PADRAO]
    for r in mega.itertuples(index=False):
        linhas.append({"Tipo": "Agente", "Código": str(int(r.COD_AGENTE)), "Nome / regra": str(r.NOME_AGENTE or ""), "Juros": "271", "Baixas": "425",
                       "Observação": "Plano de contas: grupo financeiro Empréstimos"})
    return pd.DataFrame(linhas)


@st.cache_data(ttl=3600, show_spinner=False)
def _nome_agente(cod: int) -> str:
    r = buscar_agentes(str(int(cod)))
    return "" if r.empty else str(r.iloc[0]["NOME_AGENTE"])


def _quando(e: dict) -> str:
    if not e.get("em"):
        return "Incluído antes do registro de quem e quando."
    try:
        return f"Incluído por {e.get('por') or '—'} em {datetime.fromisoformat(e['em']):%d/%m/%Y %H:%M}."
    except ValueError:
        return f"Incluído por {e.get('por') or '—'}."


def render(usuario: str) -> None:
    """Seção da tela Admin (Acessos): regras das Inconsistências, só para o administrador padrão."""
    st.subheader("❌ Regras das Inconsistências")
    st.caption("Todo agente do plano de contas (grupo Empréstimos) já segue a regra padrão. Aqui ficam os agentes que você inclui à mão: eles entram sem regra "
               "(padrão: juros 270 e baixa 116) e você configura dentro do agente.")

    dados = cfg.carregar()
    mega = carregar_agentes_emprestimo()
    cods_padrao = {int(c) for c in mega["COD_AGENTE"]} | set(cfg.FIXOS_FINANCIAMENTO)
    cods_manual = {e["agente"] for e in dados["excecoes"]}

    # ── Incluir agente: busca por código ou nome; cada resultado diz se já está no padrão ou se já foi incluído ──
    c_t, c_r, c_b = st.columns([3, 3, 1], vertical_alignment="bottom")
    texto = c_t.text_input("Incluir agente (busque por nome ou código)", key="icfg_agente_txt", placeholder="Digite o nome ou o código do agente", icon=":material/search:")
    achados = buscar_agentes(cfg.so_texto_seguro(texto)) if texto.strip() else pd.DataFrame(columns=["COD_AGENTE", "NOME_AGENTE"])
    achados = achados.reset_index(drop=True)

    def _rotulo(i: int) -> str:
        cod = int(achados.loc[i, "COD_AGENTE"])
        marca = "  ·  já está no padrão" if cod in cods_padrao else "  ·  já incluído" if cod in cods_manual else ""
        return f"{achados.loc[i, 'NOME_AGENTE']} · {cod}{marca}"

    escolhido = c_r.selectbox("Resultado", list(achados.index), format_func=_rotulo, index=None, key="icfg_agente_sel",
                              placeholder="Escolha o agente" if len(achados) else "Digite a busca ao lado", disabled=achados.empty)
    cod_esc = None if escolhido is None else int(achados.loc[escolhido, "COD_AGENTE"])
    bloqueado = cod_esc is not None and (cod_esc in cods_padrao or cod_esc in cods_manual)
    if texto.strip() and achados.empty:
        st.caption("Nenhum agente encontrado (digite 2 letras ou mais do nome, ou o código inteiro).")
    elif len(achados) >= 30:
        st.caption("A lista traz no máximo 30 agentes; refine a busca se não achar o que procura.")
    if c_b.button("Incluir", icon=":material/add:", key="icfg_add_ag", use_container_width=True, disabled=cod_esc is None or bloqueado):
        dados["excecoes"] = [e for e in dados["excecoes"] if e["agente"] != cod_esc] + [
            {"agente": cod_esc, "juros": "270", "baixas": [116], "obs": "", "por": usuario, "em": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")}]
        st.session_state["_icfg_novo"] = cod_esc
        _gravar(dados, usuario, f"Agente {cod_esc} incluído sem regra. Configure abaixo.")
    if bloqueado:
        st.caption("Esse agente já está no padrão de empréstimos." if cod_esc in cods_padrao else "Esse agente já foi incluído; configure-o na lista abaixo.")

    # ── Agentes incluídos à mão: um por linha; dentro de cada um fica a configuração ──
    exc = sorted(dados["excecoes"], key=lambda e: (e.get("em", ""), e["agente"]), reverse=True)
    n_sem = sum(_sem_regra(e) for e in exc)
    st.markdown(f"**{len(exc)} agente(s) incluído(s) à mão**" + (f" · {n_sem} sem regra" if n_sem else ""))
    novo = st.session_state.pop("_icfg_novo", None)
    for e in exc:
        cod = e["agente"]
        nome = _nome_agente(cod) or "(sem nome)"
        estado = "🟡 Sem regra" if _sem_regra(e) else f"juros {e['juros']} · baixa {_fmt_baixas(e['baixas'])}"
        with st.expander(f"{nome} · {cod}   —   {estado}", expanded=(cod == novo)):
            c1, c2 = st.columns(2)
            juros = c1.segmented_control("Classe de juros", ["270", "271"], default=e["juros"], key=f"icfg_j_{cod}",
                                         help="270 = juros passivo (padrão); 271 = juros s/ empréstimos e financiamentos, aceito só no lançamento (Contas a Pagar); na movimentação continua sendo erro")
            baixas = c2.multiselect("Baixas aceitas", list(cfg.BAIXAS_VALIDAS), default=e["baixas"], key=f"icfg_b_{cod}", format_func=lambda b: cfg.BAIXAS_VALIDAS[b])
            obs = st.text_input("Observação", value=e.get("obs", ""), key=f"icfg_o_{cod}", placeholder="Ex.: juros s/ financiamento só no lançamento")
            st.caption(_quando(e))
            b1, b2, _ = st.columns([1, 1, 4])
            if b1.button("Salvar", icon=":material/check:", key=f"icfg_sv_{cod}", use_container_width=True, disabled=not juros or not baixas):
                dados["excecoes"] = [x for x in dados["excecoes"] if x["agente"] != cod] + [{**e, "juros": juros, "baixas": sorted(baixas), "obs": obs.strip()}]
                _gravar(dados, usuario, f"Agente {cod} salvo.", limpar=[f"icfg_j_{cod}", f"icfg_b_{cod}", f"icfg_o_{cod}"])
            if b2.button("Remover", icon=":material/delete:", key=f"icfg_rm_{cod}", use_container_width=True):
                dados["excecoes"] = [x for x in dados["excecoes"] if x["agente"] != cod]
                _gravar(dados, usuario, f"Agente {cod} removido.", limpar=[f"icfg_j_{cod}", f"icfg_b_{cod}", f"icfg_o_{cod}"])
    if not exc:
        st.caption("Nenhum agente incluído à mão.")

    # ── APs do mês ──
    with st.expander(f"APs do mês ({len(dados['aps'])})"):
        c1, c2, c3 = st.columns([1, 3, 1], vertical_alignment="bottom")
        ap = c1.number_input("Número da AP", min_value=1, step=1, value=None, key="icfg_ap", format="%d")
        obs_ap = c2.text_input("Observação", key="icfg_ap_obs", placeholder="Ex.: Nelson Mayrinck, doc. 8600, parcela 9")
        if c3.button("Incluir AP", icon=":material/add:", key="icfg_add_ap", use_container_width=True, disabled=ap is None):
            dados["aps"] = [a for a in dados["aps"] if a["ap"] != int(ap)] + [{"ap": int(ap), "ate": cfg.fim_do_mes().isoformat(), "obs": obs_ap.strip()}]
            _gravar(dados, usuario, f"AP {int(ap)} incluída até {cfg.fim_do_mes():%d/%m/%Y}.")
        st.caption(f"A AP vale até {cfg.fim_do_mes():%d/%m/%Y}; depois disso some da lista sozinha e volta a ser conferida.")
        for a in dados["aps"]:
            ate = date.fromisoformat(a["ate"])
            c_a, c_x = st.columns([6, 1], vertical_alignment="center")
            c_a.markdown(f"**AP {a['ap']}** · vale até {ate:%d/%m/%Y}{'' if ate >= date.today() else ' (vencida)'}" + (f" · {a['obs']}" if a.get("obs") else ""))
            if c_x.button("", icon=":material/close:", key=f"icfg_rap_{a['ap']}", help="Remover esta AP"):
                dados["aps"] = [x for x in dados["aps"] if x["ap"] != a["ap"]]
                _gravar(dados, usuario, f"AP {a['ap']} removida.")

    # ── Regra padrão (só consulta) ──
    padrao = _linhas_padrao(mega)
    with st.expander(f"Ver a regra padrão ({len(_PADRAO)} regras e {len(mega)} agentes do plano de contas)"):
        busca = st.text_input("Pesquisar no padrão", key="icfg_busca", placeholder="Código ou nome do agente", icon=":material/search:")
        v = padrao
        if busca.strip():
            t = busca.strip().upper()
            v = v[v["Código"].str.upper().str.contains(t, regex=False) | v["Nome / regra"].str.upper().str.contains(t, regex=False)]
        st.dataframe(v, hide_index=True, width="stretch", height=320,
                     column_config={"Tipo": st.column_config.TextColumn(width="small"), "Código": st.column_config.TextColumn(width="small"),
                                    "Juros": st.column_config.TextColumn(width="small"), "Baixas": st.column_config.TextColumn(width="small"),
                                    "Observação": st.column_config.TextColumn(width="large")})

    if st.session_state.get("_icfg_ok"):
        st.toast(st.session_state.pop("_icfg_ok"))


def _gravar(dados: dict, usuario: str, msg: str, limpar: list | None = None) -> None:
    cfg.salvar(dados, usuario)
    st.cache_data.clear()                      # a lista de inconsistências lê a configuração: refaz na próxima abertura
    st.session_state["_icfg_ok"] = msg
    for k in ["icfg_ap", "icfg_ap_obs", "icfg_agente_txt", "icfg_agente_sel"] + list(limpar or []):
        st.session_state.pop(k, None)
    st.rerun()
