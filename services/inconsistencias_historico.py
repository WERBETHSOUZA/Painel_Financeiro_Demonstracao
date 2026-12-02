"""
services/inconsistencias_historico.py
=====================================
Histórico das Inconsistências de Lançamentos: guarda todo erro que a consulta já encontrou, para ver o mês inteiro mesmo depois de corrigido no Mega.
Um arquivo JSON por mês do lançamento em `config/inconsistencias_historico/AAAA-MM.json` (fora do Git), com cópia diária em `backup/`.

Cada erro tem: a linha como a consulta devolve, `primeira_vista`, `ultima_vista` e `corrigido_em` (vazio = ainda aberto).
O erro que some da consulta passa a "Corrigido" na data do registro; se voltar a aparecer, reabre. Chave do erro: organização + nº do lançamento + regra.

O registro roda de hora em hora (thread do app, ou `python tools/registrar_inconsistencias.py`): consulta o mês anterior e o atual e atualiza os arquivos.
Erro que nasce e é corrigido dentro da mesma hora pode não ser visto.
"""
import json
import logging
import os
import shutil
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

PASTA = Path(__file__).resolve().parent.parent / "config" / "inconsistencias_historico"
MAX_BACKUPS_POR_MES = 10
_TRAVA = threading.Lock()
_log = logging.getLogger("inconsistencias_historico")


def _chave(r) -> str:
    return f"{int(r['ORGANIZACAO'])}|{int(r['NUM_LANCTO'])}|{r['CATEGORIA_ERRO']}"


def _nativo(v):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(v).strftime("%Y-%m-%d")
    if hasattr(v, "item"):
        return v.item()
    return v


def _arquivo(mes: str) -> Path:
    return PASTA / f"{mes}.json"


def _ler(mes: str) -> dict:
    try:
        return json.loads(_arquivo(mes).read_text(encoding="utf-8")).get("erros", {})
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _gravar(mes: str, erros: dict, hoje: date) -> None:
    PASTA.mkdir(parents=True, exist_ok=True)
    arq = _arquivo(mes)
    if arq.exists():
        bk = PASTA / "backup"
        bk.mkdir(exist_ok=True)
        if not list(bk.glob(f"{mes}_{hoje:%Y%m%d}_*.json")):              # uma cópia por dia e por mês, a primeira gravação do dia
            shutil.copy2(arq, bk / f"{mes}_{hoje:%Y%m%d}_{datetime.now():%H%M%S}.json")
            for antigo in sorted(bk.glob(f"{mes}_*.json"))[:-MAX_BACKUPS_POR_MES]:
                antigo.unlink(missing_ok=True)
    tmp = arq.with_suffix(".tmp")
    tmp.write_text(json.dumps({"mes": mes, "atualizado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "erros": erros}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, arq)


def _meses(ini: date, fim: date) -> list:
    saida, d = [], ini.replace(day=1)
    while d <= fim:
        saida.append(f"{d:%Y-%m}")
        d = (d + timedelta(days=32)).replace(day=1)
    return saida


def registrar(df: pd.DataFrame, ini: date, fim: date, hoje: date | None = None) -> dict:
    """Atualiza o histórico com o resultado da consulta do período [ini, fim]: novos erros entram, os que sumiram viram Corrigido, os que voltaram reabrem."""
    hoje = hoje or date.today()
    novos = corrigidos = reabertos = 0
    linhas = {}
    for r in df.to_dict("records"):
        linhas[_chave(r)] = {k: _nativo(v) for k, v in r.items()}
    with _TRAVA:
        for mes in _meses(ini, fim):
            erros = _ler(mes)
            vistos = {k for k, v in linhas.items() if (v.get("DATA") or "")[:7] == mes}
            for k in vistos:
                velho = erros.get(k)
                if velho is None:
                    erros[k] = {**linhas[k], "primeira_vista": hoje.isoformat(), "ultima_vista": hoje.isoformat(), "corrigido_em": None}
                    novos += 1
                else:
                    reabertos += 1 if velho.get("corrigido_em") else 0
                    erros[k] = {**linhas[k], "primeira_vista": velho.get("primeira_vista") or hoje.isoformat(), "ultima_vista": hoje.isoformat(), "corrigido_em": None}
            for k, v in erros.items():
                if k not in vistos and not v.get("corrigido_em") and ini.isoformat() <= (v.get("DATA") or "") <= fim.isoformat():
                    v["corrigido_em"] = hoje.isoformat()
                    corrigidos += 1
            _gravar(mes, erros, hoje)
    return {"novos": novos, "corrigidos": corrigidos, "reabertos": reabertos, "abertos": len(linhas)}


def carregar_periodo(ini: date, fim: date) -> pd.DataFrame:
    """Todos os erros do histórico com data de lançamento no período (abertos e corrigidos)."""
    reg = []
    for mes in _meses(ini, fim):
        reg.extend(v for v in _ler(mes).values() if ini.isoformat() <= (v.get("DATA") or "") <= fim.isoformat())
    df = pd.DataFrame(reg)
    if not df.empty:
        df["DATA"] = pd.to_datetime(df["DATA"])
    return df


def combinar(df_vivo: pd.DataFrame, ini: date, fim: date, hoje: date | None = None) -> pd.DataFrame:
    """Visão "Todos do mês": o que a consulta acha agora (Aberto) mais o que o histórico guardou e já não aparece (Corrigido).
    Colunas extras: SITUACAO, PRIMEIRA_VISTA, CORRIGIDO_EM, DIAS_ABERTO."""
    hoje = hoje or date.today()
    hist = carregar_periodo(ini, fim)
    vivo = df_vivo.copy()
    chaves_vivas = set(vivo.apply(_chave, axis=1)) if not vivo.empty else set()
    vistas = {}
    if not hist.empty:
        hist["_k"] = hist.apply(_chave, axis=1)
        vistas = dict(zip(hist["_k"], hist["primeira_vista"]))
    if not vivo.empty:
        vivo["SITUACAO"] = "Aberto"
        vivo["PRIMEIRA_VISTA"] = [vistas.get(k, hoje.isoformat()) for k in vivo.apply(_chave, axis=1)]
        vivo["CORRIGIDO_EM"] = None
    partes = [vivo] if not vivo.empty else []
    if not hist.empty:
        c = hist[~hist["_k"].isin(chaves_vivas)].copy()
        if not c.empty:
            c["SITUACAO"] = "Corrigido"
            c["PRIMEIRA_VISTA"] = c["primeira_vista"]
            c["CORRIGIDO_EM"] = c["corrigido_em"].fillna(hoje.isoformat())
            partes.append(c[[x for x in c.columns if x not in ("_k", "primeira_vista", "ultima_vista", "corrigido_em")]])
    if not partes:
        return pd.DataFrame()
    saida = pd.concat(partes, ignore_index=True)
    fim_vida = pd.to_datetime(saida["CORRIGIDO_EM"]).fillna(pd.Timestamp(hoje))
    saida["DIAS_ABERTO"] = (fim_vida - pd.to_datetime(saida["PRIMEIRA_VISTA"])).dt.days
    return saida.sort_values(["SITUACAO", "ORGANIZACAO", "COD_FILIAL", "DATA", "NUM_LANCTO"], ascending=[True, True, True, True, True]).reset_index(drop=True)


def registrar_mes_atual_e_anterior(hoje: date | None = None) -> dict:
    """Consulta o mês anterior e o atual (o anterior ainda recebe correções nos primeiros dias) e registra. Levanta erro se a consulta falhar:
    sem consulta não se fecha nada como corrigido."""
    from services.data_service import calcular_aps_erro
    hoje = hoje or date.today()
    ini = (hoje.replace(day=1) - timedelta(days=1)).replace(day=1)
    fim = (hoje.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    total = {"novos": 0, "corrigidos": 0, "reabertos": 0, "abertos": 0}
    for a in (ini, hoje.replace(day=1)):
        z = (a.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        df = calcular_aps_erro(a.strftime("%d/%m/%Y"), z.strftime("%d/%m/%Y"))
        if df is None or "NUM_LANCTO" not in df.columns:
            df = pd.DataFrame(columns=["ORGANIZACAO", "NUM_LANCTO", "CATEGORIA_ERRO", "DATA"])
        r = registrar(df, a, z, hoje)
        for k in total:
            total[k] += r[k]
    return total


_MARCA = PASTA / "ultimo_registro.json"
INTERVALO_MIN = 55                      # minutos mínimos entre dois registros (a thread confere a cada 10 min)


def _registrou_ha_pouco(agora: datetime) -> bool:
    try:
        ultimo = datetime.fromisoformat(json.loads(_MARCA.read_text(encoding="utf-8")).get("quando", ""))
        return agora - ultimo < timedelta(minutes=INTERVALO_MIN)
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        return False


def registrar_se_preciso() -> None:
    """Registra se o último registro tem mais de ~1 hora (marca em ultimo_registro.json). Erros vão para o log; nunca derrubam o app."""
    agora = datetime.now()
    if _registrou_ha_pouco(agora):
        return
    try:
        r = registrar_mes_atual_e_anterior(agora.date())
        PASTA.mkdir(parents=True, exist_ok=True)
        _MARCA.write_text(json.dumps({"quando": agora.isoformat(timespec="seconds"), "resultado": r}), encoding="utf-8")
        _log.info("Histórico de inconsistências registrado: %s", r)
    except Exception:
        _log.exception("Falha ao registrar o histórico de inconsistências")


def iniciar_registro_diario() -> threading.Thread:
    """Thread de segundo plano do app: a primeira conferência 90 s depois de subir e depois a cada 10 minutos; registra se passou ~1 hora do último."""
    def laco():
        time.sleep(90)
        while True:
            registrar_se_preciso()
            time.sleep(600)
    t = threading.Thread(target=laco, name="registro-inconsistencias", daemon=True)
    t.start()
    return t
