"""
utils/pdf_extrato_mega.py
=========================
PDF "Extrato Movimentação Conta - Fundo Fixo, Banco - (NOVO)" no mesmo layout do relatório do Mega (A4 retrato), para o botão "Exportar MEGA" do Extrato de
Movimentação Financeira Bancária. Uma conta por vez, uma conta em cada página inicial; o rodapé "Parâmetros selecionados" só aparece na última página.

Regras do relatório do Mega que este gerador repete (com uma diferença pedida: o total é SEMPRE por dia):
- cada linha traz DATA (do documento), VENCTO (prorrogado), tipo do documento, DOCUMENTO, a AÇÃO (nome) com o "Complemento:" (histórico) embaixo, CRÉDITO, DÉBITO e SALDO;
- a ordem é por DIA da data do documento e, dentro do dia, pelo número do lançamento; o saldo corre nessa ordem a partir do "Saldo Anterior";
- ao fim de cada dia vem a linha "Total do Dia dd/mm/aaaa :" (soma de crédito e débito do dia e o saldo ali), e no fim "Total Geral:".
  (O relatório do Mega traz o "Total do Dia" só uma vez por semana, com as linhas da semana em ordem de lançamento.)
"""
import re
from datetime import datetime
from io import BytesIO

import pandas as pd
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas

_W, _H = A4
_ALT_LINHA = 24.84          # distância entre as linhas, como no Mega
_LIM_LINHAS = 806           # as linhas não passam daqui (acima do rodapé)
_TOPO_1A = 184              # 1ª linha da conta (depois do "Saldo Anterior")
_TOPO_DEMAIS = 172          # 1ª linha das páginas seguintes
_X_CRED, _X_DEB, _X_SALDO = 461, 520, 589   # bordas direitas dos valores
_X_DOC, _L_DOC = 124, 80    # coluna DOCUMENTO: cabe o número inteiro (até 20 dígitos); mais comprido diminui a letra, sem cortar nem sobrepor, e continua copiável
_X_ACAO = 208               # a AÇÃO começa depois da coluna DOCUMENTO
_COL_ACAO_LARG = 205        # largura da coluna AÇÃO (o texto maior é cortado, como no Mega)
_CINZA_FAIXA = (0.80, 0.80, 0.80)


def _fmt(v) -> str:
    v = 0.0 if v is None or pd.isna(v) else float(v)
    if abs(v) < 0.005:
        v = 0.0
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _data(v) -> str:
    return "" if v is None or pd.isna(v) else pd.Timestamp(v).strftime("%d/%m/%Y")


_CONTROLE = re.compile("[" + "".join(chr(c) for c in list(range(0, 32)) + list(range(127, 160))) + "]")


def _limpo(v) -> str:
    """Texto sem caracteres de controle (o histórico às vezes traz quebra de linha ou lixo, que sairia como um quadradinho preto)."""
    return "" if v is None or (not isinstance(v, str) and pd.isna(v)) else _CONTROLE.sub(" ", str(v)).strip()


def _corta(texto: str, fonte: str, tam: float, largura: float) -> str:
    texto = _limpo(texto)
    if stringWidth(texto, fonte, tam) <= largura:
        return texto
    while texto and stringWidth(texto, fonte, tam) > largura:
        texto = texto[:-1]
    return texto


def _prepara_conta(conta: dict) -> dict:
    """Ordena por dia e nº do lançamento, calcula o saldo corrido e os totais de cada dia."""
    d = conta["lancamentos"].copy()
    saldo = float(conta.get("saldo_anterior") or 0.0)
    itens: list = []
    if d.empty:
        return {**conta, "itens": itens, "tot_cred": 0.0, "tot_deb": 0.0, "saldo_final": saldo}
    d["_dia"] = pd.to_datetime(d["DATA_DOCUMENTO"]).dt.normalize()
    d = d.sort_values(["_dia", "NUM_LANCAMENTO"], kind="stable")
    tot_cred = tot_deb = 0.0
    for dia, g in d.groupby("_dia", sort=True):
        s_cred = s_deb = 0.0
        for r in g.itertuples(index=False):
            v = 0.0 if pd.isna(r.VALOR) else float(r.VALOR)
            cred, deb = (v, 0.0) if v > 0 else (0.0, -v)
            saldo = round(saldo + v, 2)
            s_cred += cred
            s_deb += deb
            itens.append(("linha", {"data": _data(r.DATA_DOCUMENTO), "vencto": _data(r.DATA_PRORROGADA), "tipo": _limpo(r.TIPO_DOCUMENTO),
                                    "doc": _limpo(r.DOCUMENTO), "acao": _limpo(r.ACAO), "compl": _limpo(r.HISTORICO),
                                    "cred": cred, "deb": deb, "saldo": saldo}))
        itens.append(("dia", {"data": _data(dia), "cred": s_cred, "deb": s_deb, "saldo": saldo}))
        tot_cred += s_cred
        tot_deb += s_deb
    return {**conta, "itens": itens, "tot_cred": tot_cred, "tot_deb": tot_deb, "saldo_final": saldo}


def _paginar(conta: dict, topo_1a: float = _TOPO_1A) -> list:
    """Distribui os itens da conta em páginas: devolve [[(item, topo_y), ...], ...]. A 1ª página reserva o "Saldo Anterior"."""
    paginas, atual, y = [], [], topo_1a
    for tipo, dado in conta["itens"]:
        if tipo == "linha":
            if y + _ALT_LINHA > _LIM_LINHAS:
                paginas.append(atual)
                atual, y = [], _TOPO_DEMAIS
            atual.append((("linha", dado), y))
            y += _ALT_LINHA
        else:                                         # total do dia: logo depois da última linha dele
            if y + 17.2 > _LIM_LINHAS:
                paginas.append(atual)
                atual, y = [], _TOPO_DEMAIS
            atual.append((("dia", dado), y + 4.2))
            y += 17.2
    if y + 30 > 770:                                  # o Total Geral e o rodapé precisam de espaço
        paginas.append(atual)
        atual, y = [], _TOPO_DEMAIS
    atual.append((("geral", None), y + 4.2))
    paginas.append(atual)
    return paginas


_DY_RESUMO = 41             # espaço que o bloco de resumo ocupa no topo da 1ª página (empurra o cabeçalho das colunas e as linhas)


def gerar_pdf_extrato_mega(contas: list, dt_ini, dt_fim, usuario: str = "", computador: str = "", agora: datetime | None = None, com_resumo: bool = False) -> bytes:
    """`contas`: lista de dicts com `lancamentos` (DataFrame da consulta, só as linhas LANCAMENTO: DATA_DOCUMENTO, DATA_PRORROGADA, TIPO_DOCUMENTO, DOCUMENTO, ACAO,
    HISTORICO, VALOR [positivo = crédito], NUM_LANCAMENTO), `saldo_anterior`, `titulo` ("0000031 - NOME DA EMPRESA"), `banco`, `agencia`, `numero_conta`, `nome_conta` (nome fantasia da conta; aparece na linha "Banco:", e o nome do banco vai para a 3ª linha da faixa cinza) e `cod_conta`."""
    agora = agora or datetime.now()
    preparadas = [_prepara_conta(c) for c in contas]
    paginadas = [(c, _paginar(c, _TOPO_1A + (_DY_RESUMO if com_resumo and c.get("resumo") else 0))) for c in preparadas]
    total_paginas = sum(len(p) for _, p in paginadas) or 1

    buf = BytesIO()
    cv = rl_canvas.Canvas(buf, pagesize=A4)
    cv.setTitle("Extrato Movimentação Conta - Fundo Fixo, Banco - (NOVO)")

    def Y(top, tam=0.0):
        return _H - top - tam * 0.82

    def txt(x, top, s, fonte="Helvetica", tam=7, dir=False, cor=(0, 0, 0)):
        cv.setFont(fonte, tam)
        cv.setFillColorRGB(*cor)
        (cv.drawRightString if dir else cv.drawString)(x, Y(top, tam), s)

    pagina_n = 0
    for conta, paginas in paginadas:
        for i_pag, itens in enumerate(paginas):
            pagina_n += 1
            ultima_do_doc = pagina_n == total_paginas
            # faixa cinza e título
            cv.setFillColorRGB(*_CINZA_FAIXA)
            cv.rect(114, _H - 56, _W - 114, 56, stroke=0, fill=1)
            txt(575, 16, conta["titulo"], "Helvetica-Bold", 11, dir=True)
            txt(575, 35, "Extrato Movimentação Conta - Fundo Fixo, Banco - (NOVO)", "Helvetica-BoldOblique", 10, dir=True)
            if conta.get("banco"):                        # nome do banco como 3ª linha da faixa (no Mega ele fica na linha "Banco:")
                txt(575, 47, _corta(conta["banco"], "Helvetica-Oblique", 8, 440), "Helvetica-Oblique", 8, dir=True)
            # emissão e página
            txt(380, 78, "Emissão:", "Helvetica-Bold", 7)
            txt(421, 78, agora.strftime("%d/%m/%Y"), "Helvetica-Bold", 7)
            txt(462, 78, agora.strftime("%H:%M:%S"), "Helvetica-Bold", 7)
            txt(505, 78, "Página:", "Helvetica-Bold", 7)
            txt(551, 78, str(pagina_n), "Helvetica", 7, dir=True)
            txt(553, 78, "/", "Helvetica", 7)
            txt(558, 78, str(total_paginas), "Helvetica", 7)
            # filtros
            cv.setStrokeColorRGB(0, 0, 0)
            cv.setLineWidth(0.6)
            cc = (conta.get("resumo") or {}).get("conta_contabil") if com_resumo else None       # relatório com resumo: a conta contábil entra na mesma caixa dos Filtros
            cv.roundRect(20, _H - 121, 550 if cc else 349, 18, 3, stroke=1, fill=0)
            txt(24, 105, "Filtros:", "Helvetica-Bold", 9)
            txt(72, 105, "Emissão:", "Helvetica-Bold", 9)
            txt(112, 105, f" {_data(dt_ini)} a {_data(dt_fim)}", "Helvetica", 9)
            txt(268, 105, "Conta:", "Helvetica-Bold", 9)
            txt(297, 105, f" {conta['cod_conta']} a {conta['cod_conta']}", "Helvetica", 9)
            if cc:
                cod_cc, red_cc = (cc.split("|") + ["", ""])[:2]
                x = 378
                for rot, val in (("Conta Contábil:", _limpo(cod_cc)), ("Reduzido:", _limpo(red_cc))):
                    txt(x, 105, rot, "Helvetica-Bold", 8)
                    x += stringWidth(rot, "Helvetica-Bold", 8) + 3
                    txt(x, 105, val, "Helvetica", 8)
                    x += stringWidth(val, "Helvetica", 8) + 9
            # banco / agência / conta
            txt(35, 122, "Banco:", "Times-Bold", 8.2)
            nome_linha = _limpo(conta.get("nome_conta") or conta.get("banco") or "")           # nome fantasia da conta (AGN_ST_FANTASIA) na linha "Banco:"
            tam_nome = 8.0
            while tam_nome > 6.2 and stringWidth(nome_linha, "Helvetica", tam_nome) > 218:     # nome comprido: diminui a letra em vez de cortar
                tam_nome -= 0.25
            txt(66, 124, _corta(nome_linha, "Helvetica", tam_nome, 218), "Helvetica", tam_nome)
            txt(288, 122, "Agência:", "Times-Bold", 8.2)
            txt(322, 124, str(conta.get("agencia") or ""), "Helvetica", 8)
            txt(397, 122, "Conta:", "Times-Bold", 8.2)
            txt(422, 124, str(conta.get("numero_conta") or ""), "Helvetica", 8)
            if not (com_resumo and conta.get("resumo")):           # no relatório com resumo a linha "De / Código da Conta" sai: repete o período e a conta dos Filtros
                txt(47, 134, "De:", "Times-Bold", 8.2)
                txt(66, 137, _data(dt_ini), "Helvetica", 8)
                txt(114, 134, "a", "Times-Bold", 8.2)
                txt(126, 137, _data(dt_fim), "Helvetica", 8)
                txt(359, 134, "Código da Conta:", "Times-Bold", 8.2)
                txt(425, 135, str(conta["cod_conta"]), "Helvetica", 8)
            # resumo da conta (só na 1ª página, entre o "De / Código da Conta" e o cabeçalho das colunas)
            dy = 0
            if com_resumo and conta.get("resumo") and i_pag == 0:
                dy = _DY_RESUMO
                rs = conta["resumo"]
                x0, larg, alt1, alt2, topo_r = 12, _W - 18, 18, 26, 138
                cel = [("SALDO ANTERIOR", rs["saldo_anterior"], None), ("RENDIMENTOS", rs["rendimentos"], None), ("APLICAÇÕES", rs["aplicacoes"], None),
                       ("SALDO FINAL", rs["saldo_final"], None), ("TOTAL IOF / IR", rs["iof"] + rs["irrf"], f"IOF {_fmt(rs['iof'])} - IRRF {_fmt(rs['irrf'])}"),
                       ("RESGATES", rs["resgates"], None)]
                lc = larg / 3
                cv.setLineWidth(0.6)
                cv.setStrokeColorRGB(0, 0, 0)
                for k, (rot, val, sub) in enumerate(cel):
                    col, lin = k % 3, k // 3
                    x = x0 + col * lc
                    top = topo_r + (0 if lin == 0 else alt1)
                    h = alt1 if lin == 0 else alt2
                    cv.setFillColorRGB(*_CINZA_FAIXA)
                    cv.rect(x, _H - top - h, lc, h, stroke=1, fill=1)
                    txt(x + 6, top + 5, rot, "Helvetica-Bold", 7.6)
                    txt(x + lc - 6, top + 4.6, _fmt(val), "Times-Bold", 8.6, dir=True)
                    if sub:
                        txt(x + 6, top + 15.5, sub, "Helvetica", 6.6)
            # cabeçalho das colunas
            cv.setStrokeColorRGB(0, 0, 0)
            cv.setLineWidth(1.4)
            cv.line(12, _H - 147 - dy, _W - 6, _H - 147 - dy)
            for x, t in ((20, "DATA"), (53, "VENCTO"), (138, "DOCUMENTO"), (_X_ACAO, "AÇÃO")):
                txt(x, 156 + dy, t, "Times-Bold", 7.2)
            txt(_X_CRED, 156 + dy, "CRÉDITO", "Times-Bold", 7.2, dir=True)
            txt(_X_DEB, 156 + dy, "DÉBITO", "Times-Bold", 7.2, dir=True)
            txt(_X_SALDO, 156 + dy, "SALDO", "Times-Bold", 7.2, dir=True)
            cv.setLineWidth(0.8)
            cv.line(12, _H - 168 - dy, _W - 6, _H - 168 - dy)
            if i_pag == 0:
                txt(_X_CRED + 18, 171 + dy, "Saldo Anterior:", "Times-Bold", 8.2, dir=True)
                txt(_X_SALDO + 1, 171 + dy, _fmt(conta.get("saldo_anterior")), "Times-Bold", 8, dir=True)
            # itens
            for (tipo, dado), top in itens:
                if tipo == "linha":
                    txt(12, top, dado["data"])
                    txt(50, top, dado["vencto"])
                    txt(91, top, dado["tipo"])
                    tam_doc = 7.0
                    while tam_doc > 4.5 and stringWidth(dado["doc"], "Helvetica", tam_doc) > _L_DOC:   # documento muito comprido: diminui a letra (nunca corta)
                        tam_doc -= 0.25
                    txt(_X_DOC, top, dado["doc"], "Helvetica", tam_doc)
                    txt(_X_ACAO, top, _corta(dado["acao"], "Helvetica", 7, _COL_ACAO_LARG))
                    txt(_X_CRED, top, _fmt(dado["cred"]), dir=True)
                    txt(_X_DEB, top, _fmt(dado["deb"]), dir=True)
                    txt(_X_SALDO, top, _fmt(dado["saldo"]), "Times-Roman", 7, dir=True)
                    txt(_X_ACAO - 1, top + 9.5, "Complemento:", "Helvetica-Bold", 7)
                    txt(_X_ACAO + 50, top + 9.5, _corta(dado["compl"], "Helvetica", 7, _COL_ACAO_LARG - 55), "Helvetica", 7)
                elif tipo == "dia":
                    txt(380, top, f"Total do Dia {dado['data']} :", "Times-Bold", 8.5, dir=True)
                    txt(_X_CRED, top, _fmt(dado["cred"]), "Times-Bold", 8, dir=True)
                    txt(_X_DEB, top, _fmt(dado["deb"]), "Times-Bold", 8, dir=True)
                    txt(_X_SALDO, top, _fmt(dado["saldo"]), "Times-Bold", 8, dir=True)
                else:
                    cv.setLineWidth(0.5)
                    cv.line(300, _H - (top - 2), _W - 6, _H - (top - 2))
                    txt(380, top + 1, "Total Geral:", "Times-Bold", 9, dir=True)
                    txt(_X_CRED, top + 1, _fmt(conta["tot_cred"]), "Times-Bold", 8, dir=True)
                    txt(_X_DEB, top + 1, _fmt(conta["tot_deb"]), "Times-Bold", 8, dir=True)
                    txt(_X_SALDO, top + 1, _fmt(conta["saldo_final"]), "Times-Bold", 8, dir=True)
            # rodapé (só na última página do documento)
            if ultima_do_doc:
                cv.setLineWidth(1.2)
                cv.line(12, _H - 790, _W - 12, _H - 790)
                txt(14, 794, "Parâmetros selecionados:", "Helvetica-Bold", 7)
                cv.setLineWidth(0.5)
                cv.roundRect(12, _H - 822, _W - 24, 22, 3, stroke=1, fill=0)
                txt(18, 806, "Cód. Usuário:", "Helvetica-Bold", 7)
                txt(70, 806, _limpo(usuario), "Helvetica", 7)
                txt(170, 806, "Computador:", "Helvetica-Bold", 7)
                txt(220, 806, _limpo(computador), "Helvetica", 7)
                txt(12, 829, "Gerado pelo Painel Financeiro (BI) no formato do relatório do Mega", "Helvetica", 6)
            cv.showPage()
    cv.save()
    return buf.getvalue()
