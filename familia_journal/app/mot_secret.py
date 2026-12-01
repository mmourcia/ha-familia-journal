#!/usr/bin/env python3
"""Réaction automatique à des mots postés dans un groupe : une réponse par personne, tirée selon le mot trouvé.
Tout est réglé dans DATA/prive/mot_secret.json (hors du dépôt), relu à chaque message : sans ce fichier, ou avec
« actif » à false, rien ne se passe. Champs : actif, groupe (nom ou identifiant), mots ({catégorie: {formes: […],
textes: […]}}), hybride ([…], si plusieurs catégories dans le même message), paliers ({"rang": texte}, en deuxième
ligne), dernier, ignores (compléments d'un message réduit au mot), max_mots (0 : message de toute longueur),
signature (dernière ligne), total (null : membres du groupe), compter_moi, noms ({numéro: prénom}), delai,
debut (« AAAA-MM-JJ » ou « AAAA-MM-JJ HH:MM », heure de Paris : rien avant ; absent : tout de suite).
Les personnes déjà comptées sont gardées par groupe dans <dossier de données>/../mot_secret/ (effacer pour repartir)."""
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
    return c if isinstance(c, dict) and c.get("mots") else None


def ouvert(c, ts):
    """Vrai si un message envoyé à cet instant compte (champ « debut »)."""
    debut = str(c.get("debut") or "")
    return not debut or datetime.fromtimestamp(ts, jeu.TZ).strftime("%Y-%m-%d %H:%M") >= debut


def signe(c, body):
    """Le texte est l'une de nos réponses (leur dernière ligne est la signature)."""
    lignes = (body or "").strip().splitlines()
    return bool(c.get("signature")) and len(lignes) > 1 and lignes[-1].strip() == c["signature"]


def simple(s):
    """Minuscules sans accents, tout le reste (tirets, apostrophes, ponctuation) remplacé par une espace."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def motif(forme):
    """Mots entiers, au singulier ou au pluriel ; les mots d'une forme composée peuvent être collés."""
    return r"(?<![a-z0-9])" + " ?".join(re.escape(m) + "s?" for m in simple(forme).split()) + r"(?![a-z0-9])"


def formes(c, cle):
    return c["mots"][cle].get("formes") or [cle]


def trouves(c, body):
    """Catégories citées dans le message."""
    t = simple(body)
    if c.get("max_mots") and len(t.split()) > int(c["max_mots"]):
        return []
    return [k for k in c["mots"] if any(re.search(motif(x), t) for x in formes(c, k))]


def est_message(body):
    """Pour la collecte du journal : ni nos réponses, ni les messages réduits aux mots attendus."""
    c = config()
    if not c:
        return False
    if signe(c, body):
        return True
    if not trouves(c, body):
        return False
    t = simple(body)
    for x in [x for k in c["mots"] for x in formes(c, k)] + list(c.get("ignores") or []):
        t = re.sub(motif(x), " ", t)
    return not t.strip()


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


def tirage(textes, servis):
    """Un texte au hasard, sans redonner le même tant que les autres de la liste n'ont pas servi."""
    restants = [i for i in range(len(textes)) if i not in servis]
    if not restants:
        servis.clear()
        restants = list(range(len(textes)))
    i = random.choice(restants)
    servis.append(i)
    return textes[i]


def nomme(t, prenom):
    """Place le prénom ; sans prénom connu, retire sa place proprement."""
    if prenom:
        return t.replace("{Prénom}", prenom)
    t = re.sub(r"^\{Prénom\}\s*[,:]\s*", "", t)
    t = re.sub(r"(\s*:)?\s*\{Prénom\}", "", t)
    return t[:1].upper() + t[1:]


def palier(c, rang, total):
    """La deuxième ligne propre à certains rangs (chaîne vide pour les autres)."""
    if total and rang == total and c.get("dernier"):
        t = c["dernier"]
    else:
        t = (c.get("paliers") or {}).get(str(rang)) or ""
    if "{pct}" in t and (not total or rang > total):
        return ""
    return t.replace("{n}", f"{rang:02d}").replace("{pct}", str(round(100 * rang / total) if total else 0))


def reponse(c, cles, prenom, rang, total, servis):
    cle = cles[0] if len(cles) == 1 else "hybride"
    textes = c["hybride"] if cle == "hybride" else c["mots"][cle]["textes"]
    lignes = [nomme(tirage(textes, servis.setdefault(cle, [])), prenom), palier(c, rang, total), c.get("signature")]
    return "\n".join(x for x in lignes if x)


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
    cles = trouves(c, msg["body"])
    if not msg["ids"] or not cles or time.time() - msg["ts"] > AGE_MAX:
        return None
    with _VERROU:
        f = jeu.DATA.resolve().parent / "mot_secret" / (re.sub(r"[^0-9-]", "", gid) + ".json")
        st = jeu.rd(f, {"lecteurs": []})
        if any(set(msg["ids"]) & set(x["ids"]) for x in st["lecteurs"]):
            return None
        rang = len(st["lecteurs"]) + 1
        total = int(c.get("total") or 0) or membres(gid, c.get("compter_moi"))
        prenom = prenom_de(c, msg)
        servis = st.setdefault("servis", {})
        t = reponse(c, cles, prenom, rang, total, servis)
        envoyer(c, gid, t)  # en cas d'échec, la personne n'est pas comptée
        st["lecteurs"].append({"ids": msg["ids"], "prenom": prenom, "mots": cles, "ts": int(msg["ts"])})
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
        if not trouves(c, (d.get("payload") or {}).get("body") or ""):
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
