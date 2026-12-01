#!/usr/bin/env python3
"""Aperçu des pages du jeu pour l'organisateur seul : tous les états, à une adresse secrète que rien ne relie au site.

Activé par DATA/prive/apercu.json : {"cle": "au moins 16 caractères tirés au hasard"} -> <site>/apercu-<cle>/.
La phrase du trésor y est simulée dans le navigateur (mêmes règles que jeu.py, code du cadenas factice) : rien n'est
envoyé au serveur et l'état du vrai jeu n'est ni lu ni modifié."""
import html
import json
import re
import shutil
import time
from pathlib import Path

import jeu

e = html.escape

SIMU_JS = r"""
(function () {
  var S = window.SIMU, cle = "apercu-phrase", vraiFetch = window.fetch;
  function norm(s) {
    return Array.from(String(s || "").normalize("NFKD")).filter(function (c) {
      var n = c.codePointAt(0);
      return !/\p{M}/u.test(c) && n !== 0xFE0F && n !== 0x200D && (/[\p{L}\p{N}]/u.test(c) || n > 0x2000);
    }).join("").toLowerCase();
  }
  var vide = function () { return S.pieces.map(function () { return null; }); };
  var memo = { g: vide(), gagne: 0 };
  try { var v = JSON.parse(sessionStorage.getItem(cle)); if (v && v.g.length === S.pieces.length) memo = v; } catch (e) {}
  window.fetch = function (url, opt) {
    if (url !== "gagne") return vraiFetch.apply(this, arguments);
    var b = JSON.parse(opt.body), rep;
    if ("reponse" in b) {
      rep = memo.gagne && S.reponses.indexOf(norm(b.reponse)) >= 0 ? { ok: true, code: "1 2 3 4 (exemple)" } : { ok: false, question: true };
    } else {
      if (b.raz) memo = { g: vide(), gagne: 0 };
      var g = memo.g, mot = {}, j = b.j || "";
      S.pieces.forEach(function (p) { mot[p.j] = p.mot; });
      if (!memo.gagne && mot[j]) {
        var k = g.indexOf(j);
        if ("retirer" in b && k >= 0) g[k] = null;
        else if ("poser" in b) {
          var i = +b.poser;
          if (i >= 0 && i < g.length && (g[i] === null || g[i] === j)) { if (k >= 0) g[k] = null; g[i] = j; }
        }
        if (g.indexOf(null) < 0) {
          var suite = g.map(function (x) { return norm(mot[x]); }).join("|");
          if (S.phrases.some(function (p) { return p.join("|") === suite; })) memo.gagne = Math.floor(Date.now() / 1000);
        }
      }
      try { sessionStorage.setItem(cle, JSON.stringify(memo)); } catch (e) {}
      rep = { ok: true, n: g.length, grille: g.map(function (x) { return x ? mot[x] : null; }), plein: g.indexOf(null) < 0,
              gagne: memo.gagne, trouves: g.length,
              tous: S.pieces.map(function (p) { var k = g.indexOf(p.j); return { j: p.j, mot: p.mot, prenom: p.prenom, pose: k < 0 ? null : k }; }) };
      if (mot[j]) { var m = g.indexOf(j); rep.mon = { mot: mot[j], pose: m < 0 ? null : m }; }
    }
    var copie = JSON.stringify(rep);
    return Promise.resolve({ json: function () { return Promise.resolve(JSON.parse(copie)); } });
  };
})();
"""


def cle_de(site):
    try:
        cle = str(json.loads((site.prive / "apercu.json").read_text(encoding="utf-8"))["cle"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return cle if re.match(r"^[A-Za-z0-9_-]{16,64}$", cle) else ""


def ecrit(site, out):
    cle = cle_de(site)
    if not site.jeu or not cle:
        return
    d = Path(out) / f"apercu-{cle}"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    vrai, cfg = site.jeu, site.jeu["cfg"]
    maintenant = int(time.time())

    def etat(faits):
        joueurs = {j["slug"]: {"valides": [maintenant] * min(faits, len(j["etapes"])),
                               "ouvert": maintenant if faits < len(j["etapes"]) else 0} for j in cfg["joueurs"]}
        return {"cfg": cfg, "st": {"demarre": maintenant - 2 * 86400, "rythme": "jour", "test": False, "joueurs": joueurs}}

    def pose(nom, page):
        bandeau = '<main><p class="apercu">Aperçu privé : le vrai jeu n\'est pas modifié. <a href="index.html">Sommaire</a></p>'
        (d / nom).write_text(page.replace("<main>", bandeau, 1), encoding="utf-8")

    lignes = []
    try:
        for j in cfg["joueurs"]:
            total, liens = len(j["etapes"]), []
            for faits in range(total + 1):
                site.jeu = etat(faits)
                nom = f'{j["slug"]}-{faits}.html'
                pose(nom, site.page_jeu_joueur(j))
                liens.append(f'<a href="{e(nom)}">{"Fin" if faits == total else f"Étape {faits + 1}"}</a>')
            liens.append(f'<a href="phrase.html?j={e(j["slug"])}">Sa phrase</a>')
            lignes.append(f'<div class="ap-joueur"><b>{e(j["prenom"])}</b><div>{"".join(liens)}</div></div>')
        site.jeu = etat(2)
        pose("parcours.html", site.page_jeu_index())
        pieces = jeu.pieces(cfg)
        if pieces:
            prenoms = {j["slug"]: j["prenom"] for j in cfg["joueurs"]}
            try:
                reponses = json.loads((site.prive / "question.json").read_text(encoding="utf-8"))["reponses"]
            except (OSError, ValueError, KeyError):
                reponses = []
            simu = {"pieces": [{"j": s, "mot": m, "prenom": prenoms.get(s, "")} for _, m, s in pieces],
                    "phrases": [[jeu.norm(m) for _, m, _ in pieces]]
                    + [[jeu.norm(x) for x in v] for v in cfg.get("variantes", []) if isinstance(v, list)],
                    "reponses": [jeu.norm(x) for x in reponses]}
            script = "<script>window.SIMU=" + json.dumps(simu, ensure_ascii=False).replace("</", "<\\/") + ";" + SIMU_JS + "</script>"
            repere = '<script type="application/json" id="ph-data">'
            pose("phrase.html", site.page_jeu_phrase(demo=True).replace(repere, script + repere, 1))
    finally:
        site.jeu = vrai
    corps = (site.bandeau("Aperçu", "du jeu", "Page privée : ne la partage pas.")
             + '<section class="rubrique">' + ('<a class="bouton" href="phrase.html">La phrase du trésor</a>' if jeu.pieces(cfg) else "")
             + '<a class="bouton" href="parcours.html">La liste des parcours</a></section>'
             + f'<section class="rubrique">{"".join(lignes)}</section>')
    (d / "index.html").write_text(site.layout("Aperçu du jeu", corps, "../", "jeux"), encoding="utf-8")
