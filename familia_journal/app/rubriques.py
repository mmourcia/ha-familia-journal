#!/usr/bin/env python3
"""Ce que partagent la collecte, la rédaction et le site : les commandes (#flash, #off…), les votes 🏆, la typographie."""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Paris")
CMDS = ("flash", "exploit", "citation", "off", "plainte", "programme")
_CMD = re.compile(r"(?<![\w#])#[ \t]?(flash|exploit|citation|off|plainte|programme)s?(?!\w)", re.IGNORECASE)
TROPHEE = "\U0001F3C6"  # 🏆 : un vote pour le Hall of Fame


def rd(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def commande(texte):
    """(commande ou None, texte sans les commandes). La première commande écrite l'emporte."""
    m = _CMD.search(texte or "")
    if not m:
        return None, texte or ""
    propre = _CMD.sub("", texte)
    propre = re.sub(r"[ \t]{2,}", " ", propre)
    propre = re.sub(r"[ \t]+\n", "\n", propre).strip(" \n\t:,-")
    return m.group(1).lower(), propre


def typo(v):
    """Règle typographique du journal : ni tirets longs ni points de suspension en un seul caractère."""
    if isinstance(v, str):
        return v.replace("—", "-").replace("–", "-").replace("…", "...").strip()
    if isinstance(v, list):
        return [typo(x) for x in v]
    if isinstance(v, dict):
        return {k: typo(x) for k, x in v.items()}
    return v


def jour(ts):
    return datetime.fromtimestamp(ts, TZ).date().isoformat()


def decale(iso, n):
    return (datetime.fromisoformat(iso) + timedelta(days=n)).date().isoformat()


def jour_programme(ts):
    """Sans précision, un #programme écrit avant 11 h vaut pour le jour même, ensuite pour le lendemain."""
    d = datetime.fromtimestamp(ts, TZ)
    return jour(ts) if d.hour < 11 else decale(jour(ts), 1)


def masques(data):
    """Ce que le propriétaire a retiré, et les « off » qu'il a validés (overrides.json)."""
    ov = rd(Path(data) / "overrides.json", {})
    retires = ov.get("retires") or {}
    return set(retires.get("items", [])), set(retires.get("articles", [])), set((ov.get("off") or {}).get("ok", []))


def votes(data):
    """{identifiant WhatsApp du message: nombre de personnes dont la dernière réaction est 🏆}."""
    dernier = {}
    try:
        lignes = (Path(data) / "reactions.jsonl").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    for ligne in lignes:
        try:
            r = json.loads(ligne)
        except ValueError:
            continue
        parts = str(r.get("mid", "")).split("_")
        qui = "moi" if r.get("moi") else str(r.get("par") or "?")
        if len(parts) >= 3:
            dernier[(parts[2], qui)] = r.get("emoji") or ""
    total = {}
    for (mid, _), emoji in dernier.items():
        if TROPHEE in emoji:
            total[mid] = total.get(mid, 0) + 1
    return total
