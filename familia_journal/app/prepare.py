#!/usr/bin/env python3
"""Prépare le travail d'une passe : ne donne à Claude que le NOUVEAU.

Usage : python3 prepare.py <classer|raconter|collector> <dossier_de_données> <dossier_de_travail>

Écrit <dossier_de_travail>/todo.json et affiche {"n": <nombre de choses à faire>, "riches": 0}.

- classer   : les éléments pas encore classés (textes) ou pas encore examinés (photos, vidéos).
- raconter  : les billets (un par message à commande, pas encore écrit) et la une de chaque jour terminé.
- collector : le bilan du séjour, une seule fois (date COLLECTOR_LE, ou demande depuis le panneau).
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import rubriques
from rubriques import TZ
RATTRAPAGE = 3  # jours terminés dont la une peut encore être écrite
CONTEXTE = 12  # messages qui précèdent le premier nouvel élément, pour comprendre la conversation
COLLECTOR_LE = os.environ.get("COLLECTOR_LE") or "2026-12-26 22:00"
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
        "décembre"]


def load(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def jour_lettres(iso):
    d = datetime.fromisoformat(iso)
    return f"{JOURS[d.weekday()]} {d.day} {MOIS[d.month - 1]}"


def brief(i, enr=None):
    d = {k: i[k] for k in ("id", "when", "author", "kind", "text", "flags", "cmd") if i.get(k)}
    if i.get("media"):
        d["media"] = "data/real/" + i["media"]
    if i.get("poster"):
        d["poster"] = "data/real/" + i["poster"]
    if i.get("une"):
        d["demande_une"] = True  # un membre a mis le code 📰 : à valoriser
    if i.get("consigne"):
        d["consigne_proprietaire"] = i["consigne"]  # instruction du propriétaire, saisie dans le panneau d'administration
    if i.get("manuel"):
        d["ajout_manuel"] = True
    if enr is not None:
        d["rubriques"] = enr.get("classification", {}).get(i["id"], [])
        if enr.get("captions", {}).get(i["id"]):
            d["legende"] = enr["captions"][i["id"]]
    return d


def collector_du(data, enr):
    if (data / "collector.demande").exists():
        return True
    maintenant = os.environ.get("MAINTENANT") or datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    return not enr.get("collector") and maintenant >= COLLECTOR_LE


def main():
    mode, data, work = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    items = sorted(load(data / "items.json", []), key=lambda x: x["ts"])
    enr = load(data / "enrich.json", {})
    retires, retires_pages, off_ok = rubriques.masques(data)
    held = set(enr.get("hold", {})) | retires
    cl = enr.get("classification", {})
    reviewed = set(enr.get("reviewed", []))
    votes = rubriques.votes(data)
    # Un « off » reste invisible de toute la rédaction tant que le propriétaire ne l'a pas validé
    attente = {i["id"] for i in items if i.get("cmd") == "off" and i["id"] not in off_ok}
    visibles = [i for i in items if i["id"] not in held and i["id"] not in attente
                and (i["kind"] == "text" or i["id"] in reviewed)]
    todo = {"mode": mode}
    new = []

    if mode == "classer":
        new = [i for i in items if i["id"] not in held and i.get("cmd") != "off" and (
            (i["kind"] == "text" and i["id"] not in cl) or (i["kind"] != "text" and i["id"] not in reviewed))]
        todo["nouveaux"] = [brief(i) for i in new]
        n = len(new)
    elif mode == "raconter":
        billets = enr.get("billets", {})
        retouches = {}
        for r in load(data / "retouches.json", []):
            retouches.setdefault(r.get("article_id"), []).append(r["consigne"])

        a_la_une = set((rubriques.rd(data / "overrides.json", {}).get("une") or {}).get("on", []))

        def element(i):
            d = brief(i, enr)
            if i["id"] in a_la_une:
                d["demande_une"] = True
            if votes.get(i.get("mid")):
                d["votes"] = votes[i["mid"]]
            if i["id"] in enr.get("importants", []):
                d["important"] = True
            return d

        todo["billets_a_ecrire"] = []
        for i in visibles:
            if not i.get("cmd") or (i["id"] in billets and i["id"] not in retouches):
                continue
            d = {**element(i), "jour": rubriques.jour(i["ts"])}
            if i["cmd"] == "programme":
                d["jour_par_defaut"] = rubriques.jour_programme(i["ts"])
            if i["id"] in retouches:
                d["billet_existant"], d["consignes_proprietaire"] = billets.get(i["id"]), retouches[i["id"]]
            todo["billets_a_ecrire"].append(d)
        aujourdhui = os.environ.get("AUJOURDHUI") or datetime.now(TZ).date().isoformat()
        unes = enr.get("unes", {})
        todo["unes_a_ecrire"] = []
        for j in sorted({rubriques.jour(i["ts"]) for i in visibles}):
            its = [i for i in visibles if rubriques.jour(i["ts"]) == j and i.get("cmd") != "off"]
            aid = f"une-{j}"
            if j >= aujourdhui or not its or aid in retires_pages:
                continue
            if aid not in retouches and j < rubriques.decale(aujourdhui, -RATTRAPAGE):
                continue  # on ne réécrit pas tout le passé : seulement les derniers jours
            if aid not in retouches and unes.get(j) and max(i["ts"] for i in its) <= unes[j].get("jusqu_a", 0):
                continue
            g = {"jour": j, "jour_en_lettres": jour_lettres(j), "jusqu_a": max(i["ts"] for i in its),
                 "une_existante": unes.get(j), "elements": [element(i) for i in its]}
            if aid in retouches:
                g["consignes_proprietaire"] = retouches[aid]
            todo["unes_a_ecrire"].append(g)
        todo["unes_existantes"] = [{"jour": j, "titre": u.get("titre")} for j, u in sorted(unes.items())]
        n = len(todo["billets_a_ecrire"]) + len(todo["unes_a_ecrire"])
    elif mode == "collector":
        n = 0
        if visibles and collector_du(data, enr):
            billets = enr.get("billets", {})
            todo["billets"] = [{"id": i["id"], "cmd": i["cmd"], "jour": rubriques.jour(i["ts"]),
                                "auteur": i.get("author"), "texte": i.get("text"), "billet": billets.get(i["id"]),
                                "votes": votes.get(i.get("mid"), 0)} for i in visibles if i.get("cmd")]
            todo["unes"] = [{"jour": j, "titre": u.get("titre"), "chapo": u.get("chapo"), "paragraphes": u.get("paragraphes")}
                            for j, u in sorted(enr.get("unes", {}).items()) if f"une-{j}" not in retires_pages]
            photos = [i for i in visibles if i["kind"] == "photo" and i.get("cmd") != "off"]
            todo["photos"] = [{"id": i["id"], "jour": rubriques.jour(i["ts"]), "media": "data/real/" + i["media"],
                               "legende": enr.get("captions", {}).get(i["id"]), "texte": i.get("text"),
                               "important": i["id"] in enr.get("importants", []), "votes": votes.get(i.get("mid"), 0)}
                              for i in photos]
            n = 1
    else:
        sys.exit("mode inconnu : " + mode)

    contexte = []
    if mode == "classer" and new:
        first = min(i["ts"] for i in new)
        ids_new = {i["id"] for i in new}
        before = [i for i in items if i["ts"] < first and i["kind"] == "text" and i["id"] not in held
                  and i.get("cmd") != "off" and i["id"] not in ids_new]
        contexte = [brief(i) for i in before[-CONTEXTE:]]
    todo["contexte_avant"] = contexte
    work.mkdir(parents=True, exist_ok=True)
    (work / "todo.json").write_text(json.dumps(todo, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"n": n, "riches": 0}))


if __name__ == "__main__":
    main()
