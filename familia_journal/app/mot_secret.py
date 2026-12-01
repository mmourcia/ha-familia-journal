#!/usr/bin/env python3
"""Réaction automatique à un mot posté dans un groupe : une réponse numérotée, une seule fois par personne.
Tout est réglé dans DATA/prive/mot_secret.json (hors du dépôt), relu à chaque message : sans ce fichier, ou avec
« actif » à false, rien ne se passe. Champs : actif, groupe (nom ou identifiant), mot, signature, textes
({"1": …}), defaut ([…]), dernier, total (null : membres du groupe), compter_moi, noms ({numéro: prénom}), delai,
debut (« AAAA-MM-JJ » ou « AAAA-MM-JJ HH:MM », heure de Paris : rien avant ; absent : tout de suite).
Les lecteurs déjà comptés sont gardés par groupe dans <dossier de données>/../mot_secret/ (effacer pour repartir)."""
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
from datetime import datetime
from pathlib import Path

import jeu

_VERROU = threading.Lock()
_GROUPES = {}  # nom donné dans la configuration -> identifiant WhatsApp
AGE_MAX = 900  # un message plus vieux (historique rejoué à la reconnexion) est ignoré


def config():
    c = jeu.rd(jeu.DATA / "prive" / "mot_secret.json", None)
    return c if isinstance(c, dict) and c.get("mot") else None


def ouvert(c, ts):
    """Vrai si un message envoyé à cet instant compte (champ « debut »)."""
    debut = str(c.get("debut") or "")
    return not debut or datetime.fromtimestamp(ts, jeu.TZ).strftime("%Y-%m-%d %H:%M") >= debut


def signe(c, body):
    """Le texte est l'une de nos réponses (elles finissent par « — signature »)."""
    return bool(c.get("signature")) and f"— {c['signature']}" in (body or "")


def simple(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def contient(body, mot):
    return re.search(r"(?<![a-z0-9])" + re.escape(simple(mot)) + r"s?(?![a-z0-9])", simple(body)) is not None


def est_message(body):
    """Pour la collecte du journal : ni nos réponses, ni les messages réduits au mot."""
    c = config()
    if not c:
        return False
    if signe(c, body):
        return True
    return re.sub(r"[^a-z0-9]+", "", simple(body)) in (simple(c["mot"]), simple(c["mot"]) + "s")


def identifiant(nom):
    if nom not in _GROUPES:
        r = subprocess.run([sys.executable, str(Path(__file__).with_name("resolve_group.py")), nom],
                           capture_output=True, text=True, timeout=130)
        if r.returncode:
            print("mot secret : groupe introuvable.", r.stderr.strip(), file=sys.stderr, flush=True)
            return ""
        _GROUPES[nom] = r.stdout.strip()
    return _GROUPES[nom]


def membres(gid, compter_moi):
    """Nombre de lecteurs attendus d'après la liste des membres (0 : inconnu)."""
    try:
        r = jeu.waha("GET", f"/api/{jeu.SESSION}/groups/{urllib.parse.quote(gid, safe='@')}")
        liste = r.get("Participants") or r.get("participants") or (r.get("groupMetadata") or {}).get("participants") or []
        return max(0, len(liste) - (0 if compter_moi else 1))
    except Exception as exc:
        print("mot secret : membres illisibles", repr(exc), file=sys.stderr, flush=True)
        return 0


def texte(c, rang, total):
    textes = c.get("textes") or {}
    pct = round(100 * rang / total) if total else None
    t = ""
    if total and rang == total:
        t = c.get("dernier") or ""
    if not t:
        t = textes.get(str(rang)) or ""
        if "{pct}" in t and (pct is None or rang > total):
            t = ""
    if not t:
        defaut = c.get("defaut") or ["Sujet n°{n} identifié."]
        t = defaut[(rang - 1) % len(defaut)]
    return t.replace("{n}", f"{rang:02d}").replace("{pct}", str(pct))


def reponse(c, prenom, rang, total):
    t = texte(c, rang, total)
    if prenom:
        t = f"Bravo {prenom}. {t}"
    return t + (f"\n— {c['signature']}" if c.get("signature") else "")


def prenom_de(c, msg):
    noms = c.get("noms") or {}
    for i in msg["ids"]:
        if noms.get(i):
            return noms[i]
    p = str(msg.get("nom") or "").strip()
    return p if re.match(r"^[^\W\d_][\w'’-]*$", p) else ""


def traite(c, msg, envoyer):
    """Compte la personne si elle est nouvelle et répond. Renvoie le texte envoyé, sinon None."""
    gid = msg["groupe"]
    if msg["fromMe"] and not c.get("compter_moi"):
        return None
    if signe(c, msg["body"]) or not ouvert(c, msg["ts"]):  # nos propres réponses, ou trop tôt
        return None
    if not msg["ids"] or not contient(msg["body"], c["mot"]) or time.time() - msg["ts"] > AGE_MAX:
        return None
    with _VERROU:
        f = jeu.DATA.resolve().parent / "mot_secret" / (re.sub(r"[^0-9-]", "", gid) + ".json")
        st = jeu.rd(f, {"lecteurs": []})
        if any(set(msg["ids"]) & set(x["ids"]) for x in st["lecteurs"]):
            return None
        rang = len(st["lecteurs"]) + 1
        total = int(c.get("total") or 0) or membres(gid, c.get("compter_moi"))
        prenom = prenom_de(c, msg)
        t = reponse(c, prenom, rang, total)
        envoyer(c, gid, t)  # en cas d'échec, la personne n'est pas comptée
        st["lecteurs"].append({"ids": msg["ids"], "prenom": prenom, "ts": int(msg["ts"])})
        jeu.wr(f, st)
        return t


def envoyer(c, gid, t):
    a, b = (c.get("delai") or [5, 15])[:2]
    time.sleep(random.uniform(a, max(a, b)))
    try:
        jeu.waha("POST", "/api/startTyping", {"session": jeu.SESSION, "chatId": gid})
        time.sleep(random.uniform(2, 4))
        jeu.waha("POST", "/api/stopTyping", {"session": jeu.SESSION, "chatId": gid})
    except Exception:
        pass
    jeu.waha("POST", "/api/sendText", {"session": jeu.SESSION, "chatId": gid, "text": t})


def sur_evenement(d):
    """Appelé par le récepteur WAHA pour chaque événement ; travaille à part pour répondre tout de suite à WAHA."""
    try:
        c = config()
        if not c or not c.get("actif") or d.get("event") != "message.any":
            return
        if not contient((d.get("payload") or {}).get("body") or "", c["mot"]):
            return

        def travail():
            try:
                gid = identifiant(str(c.get("groupe") or ""))
                msg = jeu.from_waha(d, {gid}) if gid else None
                if msg and traite(c, msg, envoyer):
                    print("mot secret : réponse envoyée", flush=True)
            except Exception as exc:
                print("mot secret : message ignoré", repr(exc), file=sys.stderr, flush=True)
        threading.Thread(target=travail, daemon=True).start()
    except Exception as exc:
        print("mot secret : événement ignoré", repr(exc), file=sys.stderr, flush=True)
