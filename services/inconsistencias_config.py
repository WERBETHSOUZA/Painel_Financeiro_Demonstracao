"""
services/inconsistencias_config.py
==================================
Configuração das regras de Inconsistências de Lançamentos (tela do administrador). Fica em `config/inconsistencias_config.json`
(fora do Git, como as permissões) com cópia do arquivo anterior em `config/inconsistencias_backup/` a cada gravação.

Dois tipos de entrada manual:
- Exceção por agente: `juros` (270 = juros passivo, 271 = juros s/ empréstimos e financiamentos) e `baixas` (ações de baixa aceitas: 116, 425, 439, 434, 944),
  mais `por` e `em` (quem incluiu e quando). O padrão de todo agente é juros 270 e baixa 116; o agente entra "sem regra" (igual ao padrão) e é configurado depois.
- AP do mês: AP cujo juro com classe 271 está correto; vale até o último dia do mês em que foi incluída e depois some sozinha.

Sem o arquivo, parte do que já estava combinado (agente 47144 e as APs 389408/389409 do Nelson) é semeado para não mudar o resultado das regras.
"""
import calendar
import json
import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parent.parent / "config" / "inconsistencias_config.json"
MAX_BACKUPS = 30
BAIXAS_VALIDAS = {116: "116 · Contas a Pagar (normal)", 425: "425 · Financiamento", 439: "439 · ND (Contas a Pagar)",
                  434: "434 · ND (Contas a Receber)", 944: "944 · Contas a Receber (normal)"}


# Agentes de contrato de financiamento (ACC/PPE): juros s/ financiamento (classe 271) só no LANÇAMENTO (Contas a Pagar); na movimentação (Movimento Financeiro) a 271 é erro.
# Valem sempre, sem precisar incluir na tela; a baixa deles é a 116 normal (não são do grupo Empréstimos, então a regra de baixa 425 não se aplica a eles).
FIXOS_FINANCIAMENTO = {4201: "CONTRATO PPE - CONTROLE", 4202: "CONTRATO ACC - CONTROLE"}


def fim_do_mes(d: date | None = None) -> date:
    d = d or date.today()
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _padrao() -> dict:
    return {
        "excecoes": [{"agente": 47144, "juros": "271", "baixas": [116], "obs": "Fruticultura do Nordeste: juros 271 e baixa 116 normal"}],
        "aps": [{"ap": 389408, "ate": "2026-11-30", "obs": "Nelson Mayrinck (agente 23), doc. 8600, parcela 7"},
                {"ap": 389409, "ate": "2026-11-30", "obs": "Nelson Mayrinck (agente 23), doc. 8600, parcela 8"}],
    }


def _limpar(bruto: dict) -> dict:
    exc, vistos = [], set()
    for e in bruto.get("excecoes", []):
        try:
            cod = int(e["agente"])
        except (KeyError, TypeError, ValueError):
            continue
        if cod in vistos:
            continue
        vistos.add(cod)
        baixas = sorted({int(b) for b in e.get("baixas", [116]) if str(b).isdigit() and int(b) in BAIXAS_VALIDAS}) or [116]
        exc.append({"agente": cod, "juros": "271" if str(e.get("juros")) == "271" else "270", "baixas": baixas, "obs": str(e.get("obs", ""))[:200],
                    "por": str(e.get("por", ""))[:60], "em": str(e.get("em", ""))[:19]})
    aps, vistas = [], set()
    for a in bruto.get("aps", []):
        try:
            ap = int(a["ap"])
            ate = date.fromisoformat(str(a["ate"]))
        except (KeyError, TypeError, ValueError):
            continue
        if ap in vistas:
            continue
        vistas.add(ap)
        aps.append({"ap": ap, "ate": ate.isoformat(), "obs": str(a.get("obs", ""))[:200]})
    return {"excecoes": sorted(exc, key=lambda e: e["agente"]), "aps": sorted(aps, key=lambda a: a["ap"])}


def carregar(arquivo: Path = ARQUIVO) -> dict:
    try:
        return _limpar(json.loads(Path(arquivo).read_text(encoding="utf-8")))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _limpar(_padrao())


def salvar(dados: dict, quem: str, arquivo: Path = ARQUIVO) -> None:
    arquivo = Path(arquivo)
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    if arquivo.exists():
        pasta = arquivo.parent / "inconsistencias_backup"
        pasta.mkdir(exist_ok=True)
        shutil.copy2(arquivo, pasta / f"inconsistencias_config_{datetime.now():%Y%m%d_%H%M%S_%f}.json")
        for antigo in sorted(pasta.glob("inconsistencias_config_*.json"))[:-MAX_BACKUPS]:
            antigo.unlink(missing_ok=True)
    saida = {"atualizado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "atualizado_por": quem, **_limpar(dados)}
    tmp = arquivo.with_suffix(".tmp")
    tmp.write_text(json.dumps(saida, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, arquivo)


def aps_vigentes(dados: dict | None = None, hoje: date | None = None) -> set:
    """APs liberadas (como texto) ainda dentro da validade: depois do último dia do mês elas somem sozinhas."""
    hoje = hoje or date.today()
    return {str(a["ap"]) for a in (dados or carregar())["aps"] if date.fromisoformat(a["ate"]) >= hoje}


def _lista_sql(cods) -> str:
    cods = sorted({int(c) for c in cods})
    return ", ".join(str(c) for c in cods) if cods else "0"


def substituicoes_sql(dados: dict | None = None) -> dict:
    """Marcadores {{...}} que as consultas INC_03 e INC_05 recebem (lista de códigos de agente, 0 quando vazia)."""
    exc = (dados or carregar())["excecoes"]
    fixos = list(FIXOS_FINANCIAMENTO)
    return {
        "EXC_JUROS_271": _lista_sql([e["agente"] for e in exc if e["juros"] == "271"] + fixos),            # juros 271 permitido, só no lançamento (INC_05)
        "EXC_BAIXA_116": _lista_sql([e["agente"] for e in exc if 116 in e["baixas"]] + fixos),             # baixa 116 aceita (sai da INC_03)
        "FORCA_BAIXA_425": _lista_sql(e["agente"] for e in exc if e["baixas"] == [425]),                   # só 425 vale: entra na INC_03 mesmo fora do grupo EMPRÉSTIMOS
    }


def so_texto_seguro(txt: str) -> str:
    """Texto digitado para pesquisar agente, limpo para ir dentro de uma consulta (só letras, números e espaço)."""
    return re.sub(r"[^0-9A-Za-zÀ-ÿ ]", " ", str(txt or "")).strip().upper()[:40]
