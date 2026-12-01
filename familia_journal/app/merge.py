#!/usr/bin/env python3
"""Fusionne le résultat d'une passe (patch.json) dans enrich.json, sans jamais toucher à ce qui existe déjà.

Usage : python3 merge.py <classer|raconter|collector> <dossier_de_données> <patch.json> <todo.json>

Claude n'écrit jamais enrich.json : il écrit seulement un patch, et ce programme décide de ce qui entre.
"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import rubriques

# 16:20, 16h20, 14 h 39 : une heure précise (on tolère « 19h » seul, rare et souvent dans une citation)
HEURE = re.compile(r"\b\d{1,2}\s?(?::|h|\sh\s)\s?\d{2}\b")


def sans_citations(texte):
    """Retire les citations (« … » et "…") : une heure y est légitime."""
    return re.sub(r"«[^»]*»|\"[^\"]*\"", " ", texte)


def textes(d, *champs):
    """Les champs demandés, tous non vides et typographiés ; None sinon."""
    if not isinstance(d, dict):
        return None
    out = {c: rubriques.typo(d.get(c)) for c in champs}
    return out if all(isinstance(v, str) and v for v in out.values()) else None


def paragraphes(v):
    return [rubriques.typo(p) for p in v if isinstance(p, str) and p.strip()] if isinstance(v, list) else []


def valide_billet(cmd, b):
    if cmd in ("flash", "exploit"):
        return textes(b, "titre", "texte")
    if cmd == "citation":
        return textes(b, "citation", "qui")
    if cmd == "off":
        return textes(b, "texte")
    if cmd == "plainte":
        return textes(b, "texte", "signature", "reponse")
    if cmd == "programme" and isinstance(b, dict):
        lignes = []
        for x in b.get("lignes") or []:
            if isinstance(x, dict) and re.match(r"^\d{4}-\d{2}-\d{2}$", str(x.get("jour"))) and x.get("texte"):
                lignes.append(rubriques.typo({"jour": x["jour"], "heure": str(x.get("heure") or ""), "texte": str(x["texte"])}))
        return {"lignes": lignes} if lignes else None
    return None


def valide_une(groupe, u, ids):
    base = textes(u, "titre", "chapo")
    if not groupe or base is None:
        return None
    pars = paragraphes(u.get("paragraphes"))
    # Garde-fou de style : pas d'heure précise (hors citations) dans le récit
    if not pars or HEURE.search(sans_citations(" ".join([*base.values(), *pars]))):
        return None
    dedans = {e["id"] for e in groupe["elements"] if e.get("kind") == "photo"}
    return {**base, "accroche": rubriques.typo(str(u.get("accroche") or "")), "paragraphes": pars,
            "cover": u.get("cover") if u.get("cover") in dedans else "",
            "legende": rubriques.typo(str(u.get("legende") or "")), "jusqu_a": groupe["jusqu_a"]}


def valide_collector(c, todo):
    base = textes(c, "titre", "chapo")
    if base is None:
        return None
    billets = {b["id"]: b["cmd"] for b in todo.get("billets", [])}
    photos = {p["id"] for p in todo.get("photos", [])}

    def objets(cle, *champs):
        return [x for x in (textes(v, *champs) for v in c.get(cle) or []) if x]
    bilan = paragraphes(c.get("bilan"))
    if not bilan:
        return None
    return {**base, "bilan": bilan,
            "citations": [i for i in c.get("citations") or [] if billets.get(i) == "citation"][:10],
            "photos": [i for i in c.get("photos") or [] if i in photos][:30],
            "affaires": objets("affaires", "titre", "texte"),
            "distinctions": objets("distinctions", "titre", "qui", "motif")}


def main():
    mode, data, patch_p, todo_p = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4]
    patch = json.loads(Path(patch_p).read_text(encoding="utf-8"))
    todo = json.loads(Path(todo_p).read_text(encoding="utf-8"))
    if not isinstance(patch, dict):
        sys.exit("patch.json doit être un objet")
    ep = data / "enrich.json"
    enr = json.loads(ep.read_text(encoding="utf-8")) if ep.exists() else {}
    ids = {i["id"] for i in json.loads((data / "items.json").read_text(encoding="utf-8"))}
    done = 0

    if mode == "classer":
        for key in ("classification", "captions", "hold"):
            part = patch.get(key, {})
            if isinstance(part, dict):
                valid = {k: v for k, v in part.items() if k in ids}
                enr.setdefault(key, {}).update(valid)
                done += len(valid)
        rev = [i for i in patch.get("reviewed", []) if i in ids]
        enr["reviewed"] = sorted(set(enr.get("reviewed", [])) | set(rev))
        fit = [i for i in patch.get("fit", []) if i in ids]
        enr["fit"] = sorted(set(enr.get("fit", [])) | set(fit))
        imp = [i for i in patch.get("importants", []) if i in ids]
        enr["importants"] = sorted(set(enr.get("importants", [])) | set(imp))
    elif mode == "raconter":
        attendus = {x["id"]: x["cmd"] for x in todo.get("billets_a_ecrire", [])}
        ecrits = set()
        for iid, billet in (patch.get("billets") or {}).items():
            b = valide_billet(attendus.get(iid), billet)
            if b is None:
                print(f"billet refusé (incomplet ou non demandé) : {iid}")
                continue
            enr.setdefault("billets", {})[iid] = b
            ecrits.add(iid)
            done += 1
        jours = {g["jour"]: g for g in todo.get("unes_a_ecrire", [])}
        for j, u in (patch.get("unes") or {}).items():
            u = valide_une(jours.get(j), u, ids)
            if u is None:
                print(f"une refusée (incomplète, non demandée ou heure précise) : {j}")
                continue
            enr.setdefault("unes", {})[j] = u
            ecrits.add(f"une-{j}")
            done += 1
        # Retouches demandées par le propriétaire : soldées si le texte a été réécrit, abandonnées après 2 essais
        rp = data / "retouches.json"
        if rp.exists():
            tentees = {x["id"] for x in todo.get("billets_a_ecrire", []) if x.get("consignes_proprietaire")}
            tentees |= {f"une-{j}" for j, g in jours.items() if g.get("consignes_proprietaire")}
            restantes = []
            for r in json.loads(rp.read_text(encoding="utf-8")):
                if r.get("article_id") in tentees:
                    r["essais"] = r.get("essais", 0) + 1
                    if r["article_id"] in ecrits or r["essais"] >= 2:
                        continue
                restantes.append(r)
            rp.write_text(json.dumps(restantes, ensure_ascii=False, indent=1), encoding="utf-8")
    elif mode == "collector":
        c = valide_collector(patch.get("collector"), todo)
        if c is None:
            sys.exit("collector refusé (incomplet)")
        enr["collector"] = {**c, "ts": int(time.time())}
        (data / "collector.demande").unlink(missing_ok=True)
        done = 1
    else:
        sys.exit("mode inconnu : " + mode)

    tmp = ep.with_suffix(".tmp")
    tmp.write_text(json.dumps(enr, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ep)
    print(f"fusion {mode} : {done} entrée(s)")


if __name__ == "__main__":
    main()
