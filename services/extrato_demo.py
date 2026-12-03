"""Dados fictícios do Extrato de Movimentação Financeira Bancária da demonstração (no painel de produção a consulta vai direto ao Oracle).

Gera, para cada conta pedida, as mesmas colunas da consulta real: SALDO ANTERIOR, os lançamentos (com saldo corrido), o SALDO TOTAL DO DIA de cada dia com
movimento e o SALDO TOTAL DO MES. Tudo é inventado e repetível: a mesma conta e o mesmo período dão sempre o mesmo extrato."""
import random
from datetime import date, timedelta

import pandas as pd

_BANCOS = ["Banco Alfa S.A.", "Banco Beta S.A.", "Banco Gama S.A.", "Banco Delta S.A."]
_CLIENTES = ["COMERCIAL ALFA LTDA", "SUPERMERCADOS BETA", "INDUSTRIA GAMA S.A.", "DISTRIBUIDORA DELTA", "ATACADO EPSILON", "COMERCIO ZETA"]
_FORNECEDORES = ["TRANSPORTES ALFA", "ENERGIA BETA", "EMBALAGENS GAMA", "MANUTENCAO DELTA", "SERVICOS EPSILON"]
_COLUNAS = ["COD_PAD", "COD_CONTA", "BANCO", "NOME_CONTA", "COD_ORG", "NOME_ORG", "LINHA", "DATA_DOCUMENTO", "DATA_PRORROGADA", "TIPO_DOCUMENTO", "DOCUMENTO",
            "COD_ACAO", "ACAO", "HISTORICO", "NATUREZA", "VALOR", "SALDO", "NUM_LANCAMENTO", "SALDO_FUNCAO_FIM", "DIFERENCA_CONCILIACAO", "VALOR_IOF", "VALOR_IRRF"]


def _dados(conta: int) -> dict:
    rng = random.Random(conta)
    return {"banco": _BANCOS[conta % len(_BANCOS)], "agencia": f"{1000 + conta % 8000}-{conta % 10}", "numero": f"{10000 + conta * 7 % 90000}-{conta % 10}",
            "reduzido": 10 + conta % 900, "extenso": f"1110102{conta % 9 + 1:04d}"}


def dados_conta(pad: int, conta: int) -> tuple[str, str, str]:
    """Agência, número da conta e nome fantasia (o que o relatório mostra no cabeçalho)."""
    d = _dados(int(conta))
    return d["agencia"], d["numero"], f"{d['banco'].upper()} - CONTA CORRENTE"


def conta_contabil(pad: int, conta: int) -> str:
    """'conta longa|reduzido com 5 dígitos|descrição', como na consulta real."""
    d = _dados(int(conta))
    return f"{d['extenso']}|{d['reduzido']:05d}|{d['banco'].upper()} - CONTA CORRENTE"


def carregar_uma_conta(dt_ini: date, dt_fim: date, conta: int) -> pd.DataFrame:
    conta = int(conta)
    d = _dados(conta)
    rng = random.Random(f"{conta}-{dt_ini:%Y%m%d}-{dt_fim:%Y%m%d}")
    nome = f"{d['banco'].upper()} AG {d['agencia']} CC {d['numero']}"
    base = dict(COD_PAD=1, COD_CONTA=conta, BANCO=d["banco"], NOME_CONTA=nome, COD_ORG=6, NOME_ORG="EMPRESA DEMO S.A.")
    saldo_ini = round(rng.uniform(80_000, 900_000), 2)
    linhas = [dict(base, LINHA="SALDO ANTERIOR", DATA_DOCUMENTO=pd.NaT, DATA_PRORROGADA=pd.NaT, SALDO=saldo_ini)]
    saldo, num, tot_mes = saldo_ini, 100000 + conta, 0.0
    dia = dt_ini
    while dia <= dt_fim:
        if dia.weekday() < 5 and rng.random() < 0.8:
            movs = []
            for _ in range(rng.randint(1, 4)):
                tipo = rng.choices(["rec", "pag", "aplic", "resg", "rend", "iof"], weights=[34, 34, 8, 8, 8, 8])[0]
                if tipo == "rec":
                    movs.append((944, "COMERCIAL - Recebimento de Cliente", "CREDCC", rng.choice(_CLIENTES), rng.uniform(5_000, 180_000), None))
                elif tipo == "pag":
                    movs.append((401, "COMERCIAL - Pagamento a Fornecedor", "DEBCC", rng.choice(_FORNECEDORES), -rng.uniform(2_000, 120_000), None))
                elif tipo == "aplic":
                    movs.append((126, "GERAL - Aplicação Financeira", "AV DÉB", "Aplicação automática", -rng.uniform(50_000, 300_000), None))
                elif tipo == "resg":
                    movs.append((128, "GERAL - Resgate de Aplicação Financeira", "AV CRÉ", "Resgate automático", rng.uniform(50_000, 300_000), None))
                elif tipo == "rend":
                    movs.append((127, "COMERCIAL - Rendimento s/Aplicação (SD) 127", "CREDCC", "Rendimento", rng.uniform(300, 9_000), None))
                else:
                    v = rng.uniform(40, 2_500)
                    movs.append((131, "COMERCIAL - IOF e IR (C/ Contabilidade)", "AV DÉB", "IOF e IR", -v, (round(v * 0.7, 2), round(v * 0.3, 2))))
            for cod_acao, acao, tipo_doc, hist, valor, ii in movs:
                valor = round(valor, 2)
                saldo = round(saldo + valor, 2)
                tot_mes += valor
                num += 1
                linhas.append(dict(base, LINHA="LANCAMENTO", DATA_DOCUMENTO=pd.Timestamp(dia), DATA_PRORROGADA=pd.Timestamp(dia), TIPO_DOCUMENTO=tipo_doc,
                                   DOCUMENTO=str(rng.randint(10**7, 10**9)), COD_ACAO=cod_acao, ACAO=acao, HISTORICO=hist, NATUREZA="CREDITO" if valor > 0 else "DEBITO",
                                   VALOR=valor, SALDO=saldo, NUM_LANCAMENTO=num, VALOR_IOF=ii[0] if ii else None, VALOR_IRRF=ii[1] if ii else None))
            linhas.append(dict(base, LINHA=None, DATA_DOCUMENTO=pd.Timestamp(dia), DATA_PRORROGADA=pd.NaT, ACAO="SALDO TOTAL DO DIA", SALDO=saldo))
        dia += timedelta(days=1)
    linhas.append(dict(base, LINHA=None, DATA_DOCUMENTO=pd.NaT, DATA_PRORROGADA=pd.NaT, ACAO="SALDO TOTAL DO MES", VALOR=round(tot_mes, 2), SALDO=saldo,
                       SALDO_FUNCAO_FIM=saldo, DIFERENCA_CONCILIACAO=0.0))
    df = pd.DataFrame(linhas)
    for c in _COLUNAS:
        if c not in df.columns:
            df[c] = None
    return df[_COLUNAS]
