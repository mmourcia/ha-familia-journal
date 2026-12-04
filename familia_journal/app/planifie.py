#!/usr/bin/env python3
"""Actions à date fixe, lues dans <données>/prive/actions.json et exécutées une seule fois par le planificateur.

  [{"quand": "AAAA-MM-JJ HH:MM", "action": "reinit", "depuis": "AAAA-MM-JJ"},
   {"quand": "…", "action": "regler", "delai_prive": [60, 150]},
   {"quand": "…", "action": "armer"}]

« reinit » archive tout le journal (rien n'est supprimé) et note la date à partir de laquelle collecter.
« armer » active le jeu de piste, sans rien envoyer. Une action manquée (app arrêtée) est faite au démarrage suivant.
Les actions faites sont notées dans <base>/actions_faites.json."""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Paris")
DATA = Path(os.environ.get("DATA_DIR", "data/real"))
BASE = Path(os.environ.get("BASE_DIR") or DATA.resolve().parent)
# Restent en place : rubriques, portraits de famille, réglages du panneau, dossier prive, date « depuis »
A_ARCHIVER = ("items.json", "items.bak", "state.json", "reactions.jsonl", "enrich.json", "enrich.prev.json",
              "build-report.json", "overrides.json", "retouches.json", "edition.json", "collector.demande",
              "media", "soumissions")


def reinitialise():
    dest = BASE / "archives" / datetime.now(TZ).strftime("avant-reinit-%Y%m%d-%H%M%S")
    dest.mkdir(parents=True, exist_ok=True)
    deplaces = []
    for nom in A_ARCHIVER:
        if (DATA / nom).exists():
            shutil.move(str(DATA / nom), str(dest / nom))
            deplaces.append(nom)
    for f in DATA.glob("last-run*"):
        shutil.move(str(f), str(dest / f.name))
    (DATA / "media").mkdir(exist_ok=True)
    (DATA / "items.json").write_text("[]", encoding="utf-8")
    (DATA / "enrich.json").write_text("{}", encoding="utf-8")
    return dest, deplaces


def reconstruit():
    out = Path(os.environ.get("OUT_DIR", "/data/out"))
    tmp, old = out.with_name(out.name + ".plan"), out.with_name(out.name + ".old")
    shutil.rmtree(tmp, ignore_errors=True)
    r = subprocess.run([sys.executable, str(Path(__file__).parent / "build.py"), "--data", str(DATA), "--out", str(tmp)],
                       capture_output=True, timeout=300)
    if r.returncode == 0:
        shutil.rmtree(old, ignore_errors=True)
        if out.exists():
            out.rename(old)
        tmp.rename(out)


def fait(a):
    if a["action"] == "reinit":
        depuis = datetime.strptime(a["depuis"], "%Y-%m-%d").strftime("%Y-%m-%d")
        (DATA / "depuis").write_text(depuis, encoding="utf-8")
        dest, _ = reinitialise()
        reconstruit()
        return f"journal archivé dans {dest.name}, collecte à partir du {depuis}"
    if a["action"] in ("armer", "regler"):
        import jeu
        corps = {k: a[k] for k in ("delai", "delai_prive") if k in a}
        if a["action"] == "armer":
            corps["arme"] = True
        jeu.action_admin("api/jeu/regler", corps)
        return "jeu armé" if a["action"] == "armer" else "jeu réglé"
    raise ValueError("action inconnue : " + str(a["action"]))


def passe(now=None):
    now = now or datetime.now(TZ)
    try:
        actions = json.loads((DATA / "prive" / "actions.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    faites_f = BASE / "actions_faites.json"
    try:
        faites = json.loads(faites_f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        faites = {}
    comptes = []
    for a in sorted(actions, key=lambda x: x["quand"]):
        cle = f"{a['quand']} {a['action']}"
        if cle in faites or datetime.strptime(a["quand"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ) > now:
            continue
        compte = fait(a)  # en cas d'erreur, l'action n'est pas notée : elle sera retentée
        faites[cle] = {"le": now.strftime("%Y-%m-%d %H:%M:%S"), "compte": compte}
        faites_f.write_text(json.dumps(faites, ensure_ascii=False, indent=1), encoding="utf-8")
        comptes.append(f"{cle} : {compte}")
    return comptes


if __name__ == "__main__":
    for ligne in passe():
        print("action programmée", ligne, flush=True)
