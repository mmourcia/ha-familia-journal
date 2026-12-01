#!/usr/bin/env python3
"""Génère le quotidien en ligne « L'Écho de la Tribu » à partir de données JSON.

Usage : python3 build.py --data data/demo --out out

Dossier de données :
  categories.json  site + rubriques de la galerie (modifiable à la main)
  items.json       tout ce qui a été collecté (messages, photos, vidéos), avec la commande (#flash…) s'il y en a une
  enrich.json      ce que Claude ajoute : classement, légendes, billets, unes, collector, éléments mis de côté
  media/           photos et vidéos (les vignettes sont fabriquées dans media/mini/)
  prive/           données familiales (planning.json : {"AAAA-MM-JJ": [{"heure": "", "texte": ""}]}, archives, guide…)

Principe : items.json suffit pour produire un site complet (les messages à commande s'affichent tels quels).
Les messages sans commande ne sont jamais publiés. AUJOURDHUI=AAAA-MM-JJ force la date (essais).
"""
import argparse
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import rubriques
from rubriques import TZ
try:
    import jeu as jeumod  # jeu de piste (facultatif)
except Exception:
    jeumod = None
JOURS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
JOURS_L = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
POLICES = ("https://fonts.googleapis.com/css2?family=Baloo+2:wght@600;700;800&family=Nunito:ital,wght@0,400;0,600;0,700;0,800;1,600"
           "&family=Caveat:wght@700&display=swap")
e = html.escape


def rd(path, default):
    return rubriques.rd(path, default)


def dt(ts):
    return datetime.fromtimestamp(ts, TZ)


def date_de(iso):
    return datetime.fromisoformat(iso).date()


def en_lettres(iso):
    d = date_de(iso)
    return f"{JOURS_L[d.weekday()]} {d.day} {MOIS[d.month - 1]}"


def en_court(iso):
    d = date_de(iso)
    return f"{JOURS[d.weekday()].rstrip('.')} {d.day}"


def para(text):
    """Texte brut -> HTML (échappé, retours à la ligne conservés)."""
    return e(str(text or "")).replace("\n", "<br>")


def pluriel(n, mot):
    return f"{n} {mot}{'s' if n > 1 else ''}"


def heure_tri(heure):
    m = re.search(r"(\d{1,2})\s*h\s*(\d{2})?", heure or "")
    return int(m.group(1)) * 60 + int(m.group(2) or 0) if m else 24 * 60


def _version_assets():
    """Empreinte du style et du script : l'adresse change à chaque modification, le navigateur ne garde pas l'ancien."""
    h = hashlib.sha1()
    for nom in ("style.css", "app.js"):
        f = Path(__file__).parent / "static" / nom
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()[:8]


ASSET_V = _version_assets()
PHRASE_JS = (Path(__file__).parent / "static" / "phrase.js").read_text(encoding="utf-8") if (Path(__file__).parent / "static" / "phrase.js").exists() else ""


class Site:
    def __init__(self, data_dir):
        self.dir = Path(data_dir)
        cfg = rd(self.dir / "categories.json", {})
        self.meta = {"title": "La tribu", "place": "", **cfg.get("site", {})}
        self.cats = cfg.get("categories", [])
        self.items = rd(self.dir / "items.json", [])
        self.jeu = self._charge_jeu()
        self.prive = self.dir / "prive"  # données familiales : jamais dans le dépôt
        self.archives = rd(self.prive / "archives.json", [])
        self.planning = rd(self.prive / "planning.json", {})
        self.lecteur = (self.dir.parent / "lecteur" / "index.html").exists()  # journal feuilletable, servi par nginx
        self.enrich = rd(self.dir / "enrich.json", {})
        self.aujourdhui = os.environ.get("AUJOURDHUI") or datetime.now(TZ).date().isoformat()
        retires, retires_pages, off_ok = rubriques.masques(self.dir)
        held = set(self.enrich.get("hold", {}))
        reviewed = set(self.enrich.get("reviewed", []))
        self.captions = self.enrich.get("captions", {})
        self.cl = self.enrich.get("classification", {})
        self.fit = set(self.enrich.get("fit", []))
        self.billets = self.enrich.get("billets", {})
        self.votes = rubriques.votes(self.dir)
        self.unes = {j: u for j, u in self.enrich.get("unes", {}).items() if f"une-{j}" not in retires_pages}
        self.collector = self.enrich.get("collector") or None
        self.retired, self.held_items, self.pending, self.off_attente, self.visible = [], [], [], [], []
        for it in sorted(self.items, key=lambda x: x["ts"]):
            if it["id"] in retires:
                self.retired.append(it["id"])
            elif it.get("hold") or it["id"] in held:
                self.held_items.append(it["id"])
            elif it.get("cmd") == "off" and it["id"] not in off_ok:
                self.off_attente.append(it["id"])
            elif it["kind"] != "text" and it["id"] not in reviewed:
                self.pending.append(it["id"])  # publiée seulement après examen
            else:
                self.visible.append(it)
        self.by_id = {i["id"]: i for i in self.visible}
        self.tailles = {}

    # --- sélection ---
    def medias(self, jour=None):
        return [i for i in self.visible if i["kind"] != "text" and i.get("cmd") != "off"
                and (jour is None or rubriques.jour(i["ts"]) == jour)]

    def avec(self, cmd, jour=None):
        return [i for i in self.visible if i.get("cmd") == cmd and (jour is None or rubriques.jour(i["ts"]) == jour)]

    def nb_votes(self, it):
        return self.votes.get(it.get("mid"), 0)

    def billet(self, it):
        """Le billet écrit par la rédaction, sinon le message tel quel."""
        b = self.billets.get(it["id"])
        if b:
            return b
        t = rubriques.typo(it.get("text") or "")
        return {"titre": "", "texte": t, "citation": t, "qui": "", "signature": "", "reponse": ""}

    def matinale(self, jour):
        lignes = [(x.get("heure", ""), x.get("texte", "")) for x in self.planning.get(jour, [])]
        for it in self.avec("programme"):
            b = self.billets.get(it["id"])
            if b:
                lignes += [(x.get("heure", ""), x["texte"]) for x in b.get("lignes", []) if x.get("jour") == jour]
            elif rubriques.jour_programme(it["ts"]) == jour and it.get("text"):
                lignes.append(("", rubriques.typo(it["text"])))
        return sorted(lignes, key=lambda x: heure_tri(x[0]))

    def jours_editions(self):
        """Les jours qui ont une édition : un message à commande, une photo ou une une la veille, ou du nouveau le jour même."""
        jours = set()
        for it in self.visible:
            if it.get("cmd") or it["kind"] != "text":
                j = rubriques.jour(it["ts"])
                jours |= {j, rubriques.decale(j, 1)}
        jours |= {rubriques.decale(j, 1) for j in self.unes}
        jours |= {j for j in self.planning if self.matinale(j)}
        return sorted(j for j in jours if j <= self.aujourdhui)

    # --- images ---
    def vignette(self, it):
        """(chemin de la vignette, largeur, hauteur) ; la photo elle-même si la vignette ne peut pas être faite."""
        source = it.get("poster") if it["kind"] == "video" else it.get("media")
        if not source:
            return "", 4, 3
        if source in self.tailles:
            return self.tailles[source]
        src = self.dir / source
        mini = self.dir / "media" / "mini" / (Path(source).stem + ".jpg")
        rel, w, h = source, 4, 3
        try:
            if not mini.exists() and src.exists():
                mini.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-frames:v", "1",
                                "-vf", "scale='min(480,iw)':-2", "-q:v", "6", str(mini)], check=True, capture_output=True, timeout=60)
            if mini.exists():
                rel = "media/mini/" + mini.name
            out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                                  "-of", "csv=p=0", str(self.dir / rel)], check=True, capture_output=True, text=True, timeout=30).stdout
            w, h = (int(x) for x in out.strip().split(",")[:2])
        except Exception as exc:
            print("vignette impossible :", source, repr(exc), file=sys.stderr)
        self.tailles[source] = (rel, w, h)
        return self.tailles[source]

    def tuile(self, it, base, extra=""):
        rel, w, h = self.vignette(it)
        legende = self.captions.get(it["id"]) or (it.get("text") or "")[:120]
        bas = " · ".join(x for x in [legende, it.get("author", "")] if x)
        rub = " ".join(self.cl.get(it["id"], []))
        video = it["kind"] == "video"
        return (f'<a class="tuile{" video" if video else ""}" href="{base}{e(it["media"])}" data-full data-legende="{e(bas)}" '
                f'data-r="{e(rub)}"{extra} style="aspect-ratio:{w}/{h}"><img loading="lazy" decoding="async" src="{base}{e(rel)}" '
                f'alt="{e(legende or "Photo")}"></a>')

    # --- composants d'une édition ---
    def bloc(self, classe, titre, mention, corps):
        return (f'<section class="rubrique {classe}"><div class="kick"><span>{e(titre)}</span><i>{e(mention)}</i></div>{corps}</section>')

    def photo_du_billet(self, it, base):
        return self.tuile(it, base) if it["kind"] != "text" else ""

    def html_exploit(self, it, base, jour=""):
        b, v = self.billet(it), self.nb_votes(it)
        titre = f'<h3>{e(b.get("titre", ""))}</h3>' if b.get("titre") else ""
        voix = f'<span class="vote">\U0001F3C6 {v} voix</span>' if v else '<span class="vote vide">\U0001F3C6 Vote dans le groupe</span>'
        return f'<div class="exploit">{titre}<p>{para(b.get("texte"))}</p>{self.photo_du_billet(it, base)}{voix}</div>'

    def html_citation(self, it):
        b = self.billet(it)
        qui = f'<cite>{e(b["qui"])}</cite>' if b.get("qui") else ""
        return f'<blockquote><p>«\u00a0{para(b.get("citation"))}\u00a0»</p>{qui}</blockquote>'

    def html_courrier(self, it):
        b = self.billet(it)
        rep = f'<p class="reponse"><b>La rédaction répond :</b> {para(b["reponse"])}</p>' if b.get("reponse") else ""
        return (f'<div class="courrier"><p>«\u00a0{para(b.get("texte"))}\u00a0» <i>{e(b.get("signature") or "Un lecteur")}</i></p>{rep}</div>')

    def selecteur(self, jours, courant, base):
        futurs = [j for j in sorted(self.planning) if j > self.aujourdhui]
        liens = "".join(f'<a class="{"on" if j == courant else ""}" href="{base}editions/{j}.html">{e(en_court(j))}</a>' for j in jours)
        liens += "".join(f'<span>{e(en_court(j))}</span>' for j in futurs[:4])
        return f'<nav class="jours" aria-label="Les éditions">{liens}</nav>' if liens else ""

    def corps_edition(self, jour, base):
        veille = rubriques.decale(jour, -1)
        parts = []
        lignes = self.matinale(jour)
        if lignes:
            li = "".join(f'<li><b>{e(h)}</b><span>{para(t)}</span></li>' for h, t in lignes)
            parts.append(f'<section class="matinale"><h2>La <span>matinale</span></h2><ul>{li}</ul></section>')
        u, photos = self.unes.get(veille), self.medias(veille)
        if u:
            cover = self.by_id.get(u.get("cover") or "")
            if not cover or cover["kind"] != "photo":
                cover = next((p for p in photos if p["kind"] == "photo"), None)
            image = ""
            if cover:
                image = (f'<a class="grande" href="{base}{e(cover["media"])}" data-full><img src="{base}{e(cover["media"])}" alt="{e(u.get("legende", ""))}"></a>'
                         + (f'<p class="legende">{e(u["legende"])}</p>' if u.get("legende") and cover["id"] == u.get("cover") else ""))
            accroche = f'<em>{e(u["accroche"])}</em>' if u.get("accroche") else ""
            recit = "".join(f"<p>{para(p)}</p>" for p in u.get("paragraphes", []))
            parts.append(self.bloc("une", "À la une", en_lettres(veille),
                                   f'<h2>{e(u["titre"])}{accroche}</h2>{image}<p class="chapo">{para(u["chapo"])}</p>'
                                   f'<details><summary>Lire le récit</summary>{recit}</details>'))
        elif photos:
            p = next((p for p in photos if p.get("une") or p["id"] in self.enrich.get("importants", [])), photos[0])
            parts.append(self.bloc("une", "Hier en images", en_lettres(veille), self.tuile(p, base)))
        flashs = [i for i in self.avec("flash") if rubriques.jour(i["ts"]) == jour
                  or (rubriques.jour(i["ts"]) == veille and dt(i["ts"]).hour >= 20)]
        if flashs:
            corps = ""
            for it in reversed(flashs):
                b = self.billet(it)
                titre = f'<h3>{e(b["titre"])}</h3>' if b.get("titre") else ""
                corps += f'<div class="bref">{titre}<p>{para(b.get("texte"))}</p>{self.photo_du_billet(it, base)}</div>'
            parts.append(self.bloc("flash", "Flash", "en direct" if jour == self.aujourdhui else "", corps))
        exploits = sorted(self.avec("exploit", veille), key=self.nb_votes, reverse=True)
        if exploits:
            parts.append(self.bloc("exploits", "L'exploit" if len(exploits) == 1 else "Les exploits", "",
                                   "".join(self.html_exploit(i, base) for i in exploits)))
        for cmd, classe, titre, rendu in (
                ("citation", "citations", "La citation", self.html_citation),
                ("off", "off", "Le off", lambda i: f'<div class="indiscret"><p>{para(self.billet(i).get("texte"))}</p>{self.photo_du_billet(i, base)}</div>'),
                ("plainte", "courriers", "Courrier des lecteurs", self.html_courrier)):
            its = self.avec(cmd, veille)
            if its:
                parts.append(self.bloc(classe, titre, "", "".join(rendu(i) for i in its)))
        if photos:
            bande = "".join(self.tuile(p, base) for p in photos[:6])
            parts.append(self.bloc("photos", "Les photos d'hier", pluriel(len(photos), "photo"),
                                   f'<div class="bande">{bande}</div><a class="bouton" href="{base}galerie.html#j-{veille}">Ouvrir la galerie</a>'))
        demain = [i for i in self.visible if i.get("cmd") in ("exploit", "citation", "off", "plainte") and rubriques.jour(i["ts"]) == jour]
        if demain and jour == self.aujourdhui:
            parts.append(f'<p class="attente">{pluriel(len(demain), "contribution")} pour l\'édition de demain matin.</p>')
        return "".join(parts)

    def mode_emploi(self):
        lignes = [("#flash", "une actualité, publiée dans la journée"), ("#exploit", "une candidature au Hall of Fame (votez avec \U0001F3C6)"),
                  ("#citation", "une phrase mémorable"), ("#off", "une indiscrétion, publiée sans nom"),
                  ("#plainte", "le courrier des lecteurs"), ("#programme", "un rendez-vous pour la matinale")]
        li = "".join(f"<li><b>{a}</b> {b}</li>" for a, b in lignes)
        return ('<section class="rubrique emploi"><div class="kick"><span>Écrire à la rédaction</span></div>'
                f'<ul>{li}</ul><p>Les photos : rien à écrire, elles vont toutes dans la galerie.</p></section>')

    def page_edition(self, jour, jours, base):
        n = jours.index(jour) + 1
        sous = f"{en_lettres(jour).capitalize()} · n° {n}"
        corps = self.corps_edition(jour, base) or '<p class="attente">Rien à signaler ce jour-là.</p>'
        spec = (f'<section class="rubrique"><a class="bouton or" href="{base}collector.html">L\'édition collector est parue</a></section>'
                if self.collector else "")
        body = self.selecteur(jours, jour, base) + spec + corps
        return self.layout(f'{en_lettres(jour).capitalize()} · {self.meta["title"]}', body, base, "edition", compact=False, sous=sous)

    def page_accueil(self, jours):
        if jours:
            return self.page_edition(jours[-1], jours, "")
        corps = ('<section class="matinale"><h2>Rendez-vous à <span>Châtel</span></h2><p>La première édition paraîtra pendant le séjour.</p></section>'
                 + ('<section class="rubrique"><a class="bouton" href="journal/index.html">Feuilleter L\'Écho de la Tribu</a></section>' if self.lecteur else "")
                 + self.mode_emploi())
        return self.layout(self.meta["title"], self.selecteur([], "", "") + corps, "", "edition", compact=False, sous="Bientôt")

    def bandeau(self, titre, accent, texte=""):
        return f'<header class="ban"><h2>{e(titre)} <span>{e(accent)}</span></h2><p>{e(texte)}</p></header>'

    def page_galerie(self):
        medias = self.medias()
        presentes = {s for p in medias for s in self.cl.get(p["id"], [])}
        puces = '<button type="button" class="on" data-f="">Tout</button>' + "".join(
            f'<button type="button" data-f="{e(c["slug"])}">{e(c["name"])}</button>' for c in self.cats if c["slug"] in presentes)
        parts = [self.bandeau("La", "galerie", "Toutes les photos du séjour, jour par jour."), f'<div class="puces" id="puces">{puces}</div>' if presentes else ""]
        for j in sorted({rubriques.jour(p["ts"]) for p in medias}, reverse=True):
            its = self.medias(j)
            parts.append(self.bloc("jour-galerie", en_lettres(j), pluriel(len(its), "photo"),
                                   f'<div class="grille">{"".join(self.tuile(p, "") for p in its)}</div>').replace(
                '<section class="rubrique', f'<section id="j-{j}" class="rubrique', 1))
        if not medias:
            parts.append('<p class="attente">Les premières photos du groupe arriveront ici.</p>')
        return self.layout(f'La galerie · {self.meta["title"]}', "".join(parts), "", "galerie")

    def classement(self):
        return sorted(self.avec("exploit"), key=lambda i: (-self.nb_votes(i), i["ts"]))

    def html_rang(self, k, it):
        b, v = self.billet(it), self.nb_votes(it)
        nom = b.get("titre") or b.get("texte") or ""
        detail = b.get("texte") if b.get("titre") else ""
        quand = en_lettres(rubriques.jour(it["ts"]))
        return (f'<li><b>{k}</b><div><strong>{e(nom)}</strong>{f"<p>{para(detail)}</p>" if detail else ""}<small>{e(quand)}</small></div>'
                f'<span class="vote">{v}</span></li>')

    def page_palmares(self):
        parts = [self.bandeau("Hall of", "Fame", "Classé aux votes : réagissez avec \U0001F3C6 au message dans le groupe.")]
        ex = self.classement()
        if ex:
            parts.append(f'<ol class="rangs">{"".join(self.html_rang(k, i) for k, i in enumerate(ex, 1))}</ol>')
        citations = list(reversed(self.avec("citation")))
        if citations:
            parts.append(self.bloc("citations", "Le mur des citations", str(len(citations)), "".join(self.html_citation(i) for i in citations)))
        plaintes = list(reversed(self.avec("plainte")))
        if plaintes:
            parts.append(self.bloc("courriers", "Les grandes affaires du chalet", str(len(plaintes)), "".join(self.html_courrier(i) for i in plaintes)))
        if len(parts) == 1:
            parts.append('<p class="attente">Le palmarès attend ses premiers exploits : écrivez #exploit dans le groupe.</p>')
        return self.layout(f'Hall of Fame · {self.meta["title"]}', "".join(parts), "", "palmares")

    # --- édition collector ---
    def morceaux_collector(self):
        c = self.collector
        citations = [self.by_id[i] for i in c.get("citations", []) if i in self.by_id]
        photos = [self.by_id[i] for i in c.get("photos", []) if i in self.by_id]
        return c, self.classement()[:10], citations, photos

    def page_collector(self, pdf):
        c, hall, citations, photos = self.morceaux_collector()
        parts = [self.bandeau("Édition", "collector", c["titre"]),
                 f'<section class="rubrique une"><p class="chapo">{para(c["chapo"])}</p></section>']
        if pdf:
            parts.append(f'<section class="rubrique"><a class="bouton or" href="{e(pdf)}">Télécharger le supplément (PDF)</a></section>')
        if hall:
            parts.append(self.bloc("", "Le Hall of Fame définitif", "", f'<ol class="rangs">{"".join(self.html_rang(k, i) for k, i in enumerate(hall, 1))}</ol>'))
        if citations:
            parts.append(self.bloc("citations", "Les citations de la semaine", "", "".join(self.html_citation(i) for i in citations)))
        if photos:
            parts.append(self.bloc("photos", "La rétrospective", pluriel(len(photos), "photo"), f'<div class="grille">{"".join(self.tuile(p, "") for p in photos)}</div>'))
        if c.get("affaires"):
            parts.append(self.bloc("courriers", "Les grandes affaires du chalet", "", "".join(
                f'<div class="courrier"><h3>{e(a["titre"])}</h3><p>{para(a["texte"])}</p></div>' for a in c["affaires"])))
        if c.get("distinctions"):
            parts.append(self.bloc("exploits", "Les distinctions", "", "".join(
                f'<div class="exploit"><h3>{e(d["titre"])}</h3><p><b>{e(d["qui"])}</b> : {para(d["motif"])}</p></div>' for d in c["distinctions"])))
        parts.append(self.bloc("bilan", "Le bilan de la rédaction", "", "".join(f"<p>{para(p)}</p>" for p in c.get("bilan", []))))
        return self.layout(f'Édition collector · {self.meta["title"]}', "".join(parts), "", "kiosque")

    def supplement_pdf(self):
        """Supplément A4 de l'édition collector, fabriqué une seule fois (par version du collector) avec WeasyPrint."""
        if not self.collector:
            return ""
        media = self.dir / "media"
        media.mkdir(exist_ok=True)
        pdf = media / f'supplement-{self.collector.get("ts", 0)}.pdf'
        source = media / "supplement.html"
        c, hall, citations, photos = self.morceaux_collector()
        h = [f'<!doctype html><html lang="fr"><head><meta charset="utf-8"><link rel="stylesheet" href="{POLICES}"><style>{CSS_PDF}</style></head><body>',
             f'<header><h1>L\'Écho de la Tribu</h1><p>Supplément collector · Châtel</p></header><h2 class="titre">{e(c["titre"])}</h2><p class="chapo">{para(c["chapo"])}</p>']
        if hall:
            h.append('<h3>Le Hall of Fame définitif</h3><ol>' + "".join(
                f'<li><b>{e(self.billet(i).get("titre") or self.billet(i).get("texte"))}</b> ({self.nb_votes(i)} voix)</li>' for i in hall) + '</ol>')
        if citations:
            h.append('<h3>Les citations de la semaine</h3>' + "".join(self.html_citation(i) for i in citations))
        if photos:
            h.append('<h3>La rétrospective</h3><div class="photos">' + "".join(
                f'<figure><img src="{e(Path(p["media"]).name)}"><figcaption>{e(self.captions.get(p["id"], ""))}</figcaption></figure>'
                for p in photos if p["kind"] == "photo") + '</div>')
        for titre, liste, rendu in (("Les grandes affaires du chalet", c.get("affaires"), lambda a: f'<p><b>{e(a["titre"])}.</b> {para(a["texte"])}</p>'),
                                    ("Les distinctions", c.get("distinctions"), lambda d: f'<p><b>{e(d["titre"])}</b> : {e(d["qui"])}. {para(d["motif"])}</p>'),
                                    ("Le bilan de la rédaction", c.get("bilan"), lambda p: f"<p>{para(p)}</p>")):
            if liste:
                h.append(f"<h3>{titre}</h3>" + "".join(rendu(x) for x in liste))
        source.write_text("".join(h) + "</body></html>", encoding="utf-8")
        if not pdf.exists():
            outil = shutil.which("weasyprint")
            if not outil:
                print("supplément PDF : weasyprint absent", file=sys.stderr)
                return ""
            try:
                subprocess.run([outil, str(source), str(pdf)], check=True, capture_output=True, timeout=240)
            except Exception as exc:
                print("supplément PDF impossible :", repr(exc), file=sys.stderr)
                pdf.unlink(missing_ok=True)
                return ""
        return "media/" + pdf.name

    def page_kiosque(self, jours, pdf):
        parts = [self.bandeau("Le", "kiosque", "Le journal papier, les éditions et les bonus.")]
        if self.collector:
            parts.append('<section class="rubrique"><a class="bouton or" href="collector.html">Lire l\'édition collector</a>'
                         + (f'<a class="bouton" href="{e(pdf)}">Télécharger le supplément (PDF)</a>' if pdf else "") + '</section>')
        else:
            parts.append('<section class="rubrique"><div class="exploit"><h3>L\'édition collector</h3><p>Le bilan de la semaine paraîtra le 26 décembre au soir.</p></div></section>')
        cartes = []
        if self.lecteur:
            cartes.append(("journal/index.html", "Feuilleter L'Écho de la Tribu", "rouge"))
        if (self.prive / "guide_nuls.json").exists():
            cartes.append(("bonne-annee.html", "Le guide de la fin d'année pour les Nuls", "lac"))
        if self.archives:
            cartes.append(("archives/index.html", "Les archives", "prune"))
        if self.jeu and (self.jeu["st"]["demarre"] or self.jeu["st"].get("test")):
            cartes.append(("jeux/index.html", "Le jeu de piste", "pin"))
        if cartes:
            parts.append('<section class="rubrique cartes">' + "".join(f'<a class="{c}" href="{h}">{e(t)}</a>' for h, t, c in cartes) + '</section>')
        if jours:
            parts.append(self.bloc("", "Toutes les éditions", "", '<ul class="editions">' + "".join(
                f'<li><a href="editions/{j}.html"><b>{e(en_lettres(j).capitalize())}</b>'
                f'<span>{e(" ".join(self.unes.get(rubriques.decale(j, -1), {}).get(c, "") for c in ("titre", "accroche")))}</span></a></li>' for j in reversed(jours)) + '</ul>'))
        parts.append(self.mode_emploi())
        return self.layout(f'Le kiosque · {self.meta["title"]}', "".join(parts), "", "kiosque")

    # --- mise en page ---
    def layout(self, title, body, base, active, compact=True, sous=""):
        onglets = (("edition", "index.html", "\U0001F5DE\uFE0F", "Édition"), ("galerie", "galerie.html", "\U0001F4F7", "Galerie"),
                   ("palmares", "palmares.html", "\U0001F3C6", "Palmarès"), ("kiosque", "kiosque.html", "\U0001F4DA", "Kiosque"))
        actif = active if active in {o[0] for o in onglets} else "kiosque"
        barre = "".join(f'<a class="{"on" if cle == actif else ""}" href="{base}{href}"><span>{ic}</span>{nom}</a>' for cle, href, ic, nom in onglets)
        ligne = f'<p><span>En direct de Châtel</span>{f"<b>{e(sous)}</b>" if sous else ""}</p>' if not compact else ""
        return (
            '<!doctype html><html lang="fr"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
            '<meta name="robots" content="noindex, nofollow">'
            f'<title>{e(title)}</title><link rel="stylesheet" href="{POLICES}">'
            f'<link rel="stylesheet" href="{base}assets/style.css?v={ASSET_V}"></head><body>'
            f'<header class="mast{" compact" if compact else ""}"><a href="{base}index.html"><h1>L\'Écho de la Tribu</h1></a>{ligne}</header>'
            f'<main>{body}</main>'
            f'<nav class="onglets" aria-label="Rubriques">{barre}</nav>'
            '<div class="lb" id="lb" hidden><button type="button" aria-label="Fermer">×</button><div></div><p></p></div>'
            f'<script src="{base}assets/app.js?v={ASSET_V}"></script></body></html>'
        )

    # --- archives (pages de journaux anciens, référencées par QR code dans le journal papier) ---
    def ecrit_archives(self, out):
        if not self.archives:
            return
        d = Path(out) / "archives"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        src = self.prive
        for a in self.archives:
            if (src / a["image"]).exists():
                shutil.copyfile(src / a["image"], d / a["image"])  # sans les droits de la source : nginx doit pouvoir lire
        cartes = "".join(
            f'<a class="jeu-lien" style="display:block;margin-bottom:12px" href="{e(a["slug"])}.html">📰 {e(a["title"])}</a>' for a in self.archives)
        cartes += "" if not (self.prive / "guide_nuls.json").exists() else ('<a class="jeu-lien" style="display:block;margin-bottom:12px" href="../bonne-annee.html">🎉 Le guide de la fin d\'année pour les Nuls : messages de bonne année et d\'anniversaire à copier (page 46 du journal papier)</a>')
        body = ('<section class="band"><div class="wrap head"><span class="label">Souvenirs</span><h2>Archives</h2></div></section>'
                f'<section class="s band"><div class="wrap">{cartes}</div></section>')
        (d / "index.html").write_text(self.layout(f'Archives · {self.meta["title"]}', body, "../", "archives"), encoding="utf-8")
        for a in self.archives:
            rep = "".join(f'<div class="jeu-ligne"><span class="label">{e(q)}</span><b>{e(r)}</b></div>' for q, r in a.get("reponses", []))
            body = (f'<section class="band"><div class="wrap head"><span class="label">{e(a.get("kicker", "Archive"))}</span><h2>{e(a["title"])}</h2></div></section>'
                    f'<section class="s band"><div class="wrap"><p>{para(a.get("intro", ""))}</p>'
                    f'<figure class="fig"><a href="{e(a["image"])}" data-full><img src="{e(a["image"])}" alt="{e(a.get("alt", ""))}"></a>'
                    f'<figcaption>{e(a.get("legende", ""))}</figcaption></figure>'
                    + (f'<span class="label">Les réponses écrites à la main</span><div class="jeu-liste">{rep}</div>' if rep else "")
                    + '<p style="margin-top:20px"><a class="jeu-lien" href="index.html">← Toutes les archives</a></p></div></section>')
            (d / f'{a["slug"]}.html').write_text(self.layout(f'{a["title"]} · {self.meta["title"]}', body, "../", "archives"), encoding="utf-8")

    # --- guide de la fin d'année « pour les Nuls » : modèles de vœux à copier (page 46 du journal papier) ---
    def ecrit_voeux(self, out):
        A = Path(__file__).parent / "archives"  # style et script seulement
        g = rd(self.prive / "guide_nuls.json", {})
        voeux = rd(self.prive / "modeles_bonne_annee.json", [])
        anniv = rd(self.prive / "modeles_anniversaires.json", {})
        if not g or not voeux:
            return

        def bouton_copie():
            return ('<div class="vx-a"><button type="button" class="vx-copy">📋 Copier</button>'
                    '<button type="button" class="vx-share" hidden>📤 Partager</button>')

        def carte(m, num=True):
            envoi = ""
            if m.get("lien") and m.get("lien_dans_copie"):
                envoi = ' data-envoi="' + e(m["texte"] + " " + m["lien"]) + '"'
            t = ("N°" + str(m["num"]) + " · " if num and m["num"] != "bonus" else "Bonus · " if m["num"] == "bonus" else "") + m["titre"]
            lien = ""
            if m.get("lien"):
                lien = '<a class="vx-lien" href="' + e(m["lien"]) + '" target="_blank" rel="noopener noreferrer">' + e(m.get("lien_libelle", "Écouter")) + '</a>'
            return ('<article class="vx' + (" bonus" if m["num"] == "bonus" else "") + '"' + envoi + '><div class="vx-t">' + e(t) + '</div>'
                    '<div class="vx-b">' + para(m["texte"]) + '</div>' + bouton_copie() + lien + '</div></article>')

        def chap(n, titre):
            return ('<div class="nl-ch"><span class="nl-chap"><small>CHAP.</small><b>' + str(n) + '</b></span><h2>' + e(titre) + '</h2></div>')

        def encadre(icone, titre, texte):
            return ('<aside class="nl-box"><span class="nl-pic">' + icone + '</span><div><b>' + e(titre) + '</b><p>' + e(texte) + '</p></div></aside>')

        c1, c2, c3, c4, c5 = g["ch1"], g["ch2"], g["ch3"], g["ch4"], g["ch5"]
        souv = "".join('<div class="nl-date"><b>' + e(d) + '</b> ' + e(n) + ' · ' + e(a_) + '</div>' for d, n, a_ in c1["souvenez"])
        lignes = ""
        for etoiles, rep, effet in c3["lignes"]:
            blocs = "".join('<i class="' + ("on" if k < etoiles else "") + '"></i>' for k in range(5))
            lignes += ('<tr class="vx"><td class="nl-eff" aria-label="' + str(etoiles) + ' sur 5">' + blocs + '</td>'
                       '<td class="vx-b">' + para(rep) + '</td><td class="nl-eg"><em>' + e(effet) + '</em></td>'
                       '<td><div class="vx-a">' + bouton_copie()[len('<div class="vx-a">'):] + '</div></td></tr>')
        cols = ""
        for k, (titre, mots) in enumerate(c4["colonnes"]):
            cols += '<div class="nl-col' + (" jaune" if k == 1 else "") + '"><b>' + e(titre) + '</b>' + "".join("<span>" + e(m) + "</span>" for m in mots) + '</div>'
        msgs5 = "".join(carte({"num": 0, **m}, num=False) for m in c5["messages"])
        titre = g["titre"]
        haut = ('<header class="nl-top"><span class="nl-gratuit"><b>100 %</b><small>GRATUIT</small></span>'
                '<p class="nl-accroche">' + e(g["accroche"]) + '</p><div class="nl-liseret"><span>nouvelle édition</span></div>'
                '<div class="nl-ban"><h1>' + e(titre.replace(" pour les Nuls", "")) + '</h1>'
                '<div class="nl-pln"><span class="nl-pour">POUR</span><span class="nl-nuls">LES NULS</span></div></div>'
                '<div class="nl-bas"><ul>' + "".join("<li>" + e(x) + "</li>" for x in g["points"]) + '</ul>'
                '<div class="nl-mascotte"><span class="nl-bulle">' + e(g["bulle"]) + '</span><span class="nl-emoji">🤓☝️</span></div>'
                '<p class="nl-sig"><b>' + e(g["signature"][0]) + '</b><br><small>' + e(g["signature"][1]) + '</small></p></div></header>')
        ch1 = (chap(1, c1["titre"]) + '<p class="nl-intro">' + e(c1["intro"]) + '</p><div class="nl-cote"><div class="nl-cartes">'
               + "".join(carte(m, num=False) for m in anniv.get("modeles", [])) + '</div>'
               + '<aside class="nl-souv"><span class="nl-pic">🎗️</span><b>Souvenez-vous</b>' + souv + '<p>' + e(c1["souvenez_texte"]) + '</p></aside></div>')
        ch2 = (chap(2, c2["titre"]) + '<p class="nl-intro droite">' + e(c2["note"]) + '</p><div class="nl-cartes">' + "".join(carte(m) for m in voeux) + '</div>')
        ch3 = (chap(3, c3["titre"]) + '<p class="nl-tab"><b>' + e(c3["tableau"]) + '</b></p><div class="nl-defile"><table class="nl-table"><thead><tr><th>Effort</th><th>Votre réponse</th><th>Effet garanti</th><th></th></tr></thead><tbody>' + lignes + '</tbody></table></div>')
        ch4 = chap(4, c4["titre"]) + '<p class="nl-intro">' + e(c4["intro"]) + '</p><div class="nl-cols">' + cols + '</div>'
        ch5 = (chap(5, c5["titre"]) + '<div class="nl-cote"><div class="nl-cartes">' + msgs5 + '</div><div class="nl-encadres">'
               + encadre("💡", "Astuce", c5["astuce"]) + encadre("💣", "Attention !", c5["attention"]) + '</div></div>')
        pied = '<p class="nl-pied">' + e(g["pied"]) + '</p>'
        css = open(A / "guide_nuls.css", encoding="utf-8").read()
        js = open(A / "guide_nuls.js", encoding="utf-8").read()
        svg = ('<svg width="0" height="0" style="position:absolute" aria-hidden="true"><filter id="rugueux"><feTurbulence type="fractalNoise" baseFrequency="0.9" numOctaves="2" seed="4" result="b"/>'
               '<feDisplacementMap in="SourceGraphic" in2="b" scale="3.2"/></filter></svg>')
        fonts = '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Open+Sans:ital,wght@0,400;0,700;1,700;1,800&family=Special+Elite&display=swap">'
        body = ('<section class="s band"><div class="wrap">' + fonts + '<style>' + css + '</style>' + svg + '<div class="nl">' + haut
                + '<div class="nl-in">' + ch1 + ch2 + ch3 + ch4 + ch5 + pied + '</div></div></div></section><script>' + js + '</script>')
        (Path(out) / "bonne-annee.html").write_text(self.layout(titre + " · " + self.meta["title"], body, "", "voeux"), encoding="utf-8")

    # --- jeu de piste ---
    def _charge_jeu(self):
        if not jeumod:
            return None
        cfg = jeumod.config()
        return {"cfg": cfg, "st": jeumod.etat()} if cfg else None

    def _jeu_indice(self):
        """L'indice du matin : un par jour depuis le lancement, le dernier visible en haut de page."""
        cfg, st = self.jeu["cfg"], self.jeu["st"]
        indices = cfg.get("indices_du_matin") or []
        if not st["demarre"] or not indices:
            return ""
        jours = (datetime.now(TZ).date() - datetime.fromtimestamp(st["demarre"], TZ).date()).days
        vus = indices[: max(1, jours + 1)]
        return (f'<div class="jeu-card jeu-indice"><span class="label">L\'indice du matin</span><p>{para(vus[-1])}</p></div>')

    def page_jeu_index(self):
        cfg, st = self.jeu["cfg"], self.jeu["st"]
        rows = []
        for j in cfg["joueurs"]:
            ps = st["joueurs"].get(j["slug"], {"valides": [], "ouvert": 0})
            n, total = len(ps["valides"]), len(j["etapes"])
            pas = "".join(
                f'<i class="jeu-pas {"fait" if k < n else "ouvert" if k == n and ps["ouvert"] else ""}"></i>' for k in range(total))
            etat = "terminé" if n >= total else ("en cours" if ps["ouvert"] else "à venir")
            rows.append(f'<div class="jeu-ligne"><b>{e(j["prenom"])}</b><span class="jeu-pas-liste">{pas}</span><span class="label">{etat}</span></div>')
        intro = ("Le jeu est lancé : chacun suit son parcours depuis la page qui lui est réservée." if st["demarre"]
                 else "Le jeu n'a pas encore démarré.")
        body = ('<section class="band"><div class="wrap head"><span class="label">Un parcours par cousin</span><h2>Le jeu</h2></div></section>'
                f'<section class="s band"><div class="wrap">{self._jeu_indice()}<p class="empty">{e(intro)}</p>'
                f'<div class="jeu-liste">{"".join(rows)}</div>'
                + ('<p style="margin-top:20px"><a class="jeu-lien" href="phrase.html">🧩 La phrase du trésor</a></p>' if jeumod.pieces(cfg) and st["demarre"] else "")
                + ('<p style="margin-top:12px"><a class="jeu-lien" href="phrase-demo.html">🧩 Aperçu de la phrase (test)</a></p>' if jeumod.pieces(cfg) and st.get("test") else "")
                + '</div></section>')
        return self.layout(f'Le jeu · {self.meta["title"]}', body, "../", "jeux")

    def page_jeu_joueur(self, j):
        cfg, st = self.jeu["cfg"], self.jeu["st"]
        ps = st["joueurs"].get(j["slug"], {"valides": [], "ouvert": 0})
        n, total = len(ps["valides"]), len(j["etapes"])
        immediat = st.get("rythme") == "immediat"
        pistes = [("v", "Piste verte"), ("b", "Piste bleue"), ("r", "Piste rouge"), ("n", "Piste noire")]
        parts = []
        if not st["demarre"]:
            parts.append('<div class="jeu-card"><b>Le jeu n\'a pas encore démarré.</b><p>Il commence dès que le mot de départ est envoyé '
                         'dans le groupe WhatsApp, précédé de <code>Start</code>. Reviens ici ensuite.</p></div>')
        else:
            pas = "".join(
                f'<span class="jeu-rond {"fait" if k < n else "ouvert" if k == n and ps["ouvert"] else ""}">{"✓" if k < n else k + 1}</span>'
                for k in range(total))
            parts.append(f'<div class="jeu-trace"><span class="label">Ton parcours</span><div class="jeu-ronds">{pas}<span class="jeu-fanion">🏁</span></div></div>')
            parts.append(self._jeu_indice())
            for k, et in enumerate(j["etapes"]):
                c, nom_piste = pistes[min(k, len(pistes) - 1)]
                titre = et["titre"]
                tete = (f'<div class="jeu-tete"><span class="jeu-badge {c}">{k + 1}</span>'
                        f'<div><span class="label">Étape {k + 1} · {nom_piste}</span><h3>{e(titre)}</h3></div></div>')
                corps = et.get("html") or f'<p>{para(et.get("enonce", ""))}</p>'
                if k < n:
                    parts.append(f'<details class="jeu-card fait"><summary>{tete}<span class="jeu-ok">✓ validée</span></summary>{corps}</details>')
                elif k == n and ps["ouvert"]:
                    parts.append(f'<div class="jeu-card ouvert">{tete}{corps}'
                                 '<div class="jeu-rep"><span class="label">Pour répondre, écris dans le groupe WhatsApp du jeu</span>'
                                 '<div class="jeu-bulle">jeu: <i>ta réponse</i></div>'
                                 '<span class="jeu-note">Quand ta réponse est bonne, recharge cette page : l\'étape suivante apparaît.</span></div></div>')
                else:
                    quand = "dès que l'étape précédente est validée" if immediat else "demain matin, une fois l'étape précédente validée"
                    parts.append(f'<div class="jeu-card verrou">{tete}<p class="label">🔒 Verrouillée : s\'ouvre {quand}</p></div>')
            if n >= total:
                pc = next(((k, m) for k, m, s in jeumod.pieces(cfg) if s == j["slug"]), None)
                piece_html = (f'<span class="ph-badge ph-fixe">{e(pc[1])}</span>'
                              if pc else f'<span class="jeu-piece">{e(j.get("piece", ""))}</span>')
                fin = j.get("message_fin") or "Bravo, tu as fini ton parcours."
                parts.append(f'<div class="jeu-card ouvert jeu-final"><h3>{e(fin)}</h3><p>Voici le mot qui vous aidera tous à trouver la phrase code pour trouver le trésor.</p>{piece_html}'
                             f'<p><a class="jeu-lien" href="phrase.html?j={e(j["slug"])}">🧩 Va poser ton mot dans la phrase, avec les autres</a></p></div>')
            if any(k == n and ps["ouvert"] for k in range(total)):
                parts.append('<script>setTimeout(function(){location.reload()},90000)</script>')
        body = (f'<section class="band jeu-haut"><div class="wrap head"><span class="label">Parcours individuel</span><h2>{e(j["prenom"])}</h2></div></section>'
                f'<section class="s band"><div class="wrap jeu-etroit">{"".join(parts)}</div></section>')
        return self.layout(f'{j["prenom"]} · {self.meta["title"]}', body, "../", "jeux")

    def page_jeu_phrase(self, demo=False):
        """La phrase du trésor : les mots trouvés sont des badges à glisser dans l'ordre (la vérification se fait côté serveur)."""
        cfg, st = self.jeu["cfg"], self.jeu["st"]
        n = len(jeumod.pieces(cfg))
        data = json.dumps({"n": n, "demo": demo}, ensure_ascii=False).replace("</", "<\\/")
        intro = ("Chacun de vous a gagné un mot en finissant son parcours, et seul toi peux poser le tien. "
                 "Discutez, trouvez la place de chaque mot : quand le dernier mot est bien posé, la phrase est reconstituée.")
        if demo:
            intro = "[Aperçu du test : ajoute ?j=… pour jouer un joueur, sinon tous les mots sont à toi.] " + intro
        body = ('<section class="band"><div class="wrap head"><span class="label">Le trésor</span><h2>La phrase</h2></div></section>'
                '<section class="s band"><div class="wrap jeu-etroit">'
                f'<p class="empty">{e(intro)}</p>'
                '<p class="label" id="ph-compte"></p>'
                '<div class="ph-slots" id="ph-slots" aria-label="La phrase à reconstituer"></div>'
                '<p class="label" id="ph-aide"></p>'
                '<div class="ph-bac" id="ph-bac"></div>'
                '<p class="ph-msg" id="ph-msg" role="status"></p>'
                '<form class="ph-q" id="ph-q" hidden><span class="label">Dernière question, agent secret</span><strong>' + e(rd(self.prive / "question.json", {}).get("texte", "Quel est le mot de passe ?")) + '</strong>'
                '<input id="ph-q-r" type="text" autocomplete="off" autocapitalize="off" placeholder="Votre réponse en code…"><button type="submit">Répondre</button><p id="ph-q-m" role="status"></p></form>'
                '<div class="ph-code" id="ph-code" hidden><span class="label">Le cadenas de la malle</span><strong id="ph-code-v"></strong><p>Voici le code : la malle du trésor vous attend !</p></div>'
                '<canvas id="ph-fw" aria-hidden="true"></canvas>'
                '</div></section>'
                f'<script type="application/json" id="ph-data">{data}</script>'
                f'<script>{PHRASE_JS}</script>')
        return self.layout(f'La phrase · {self.meta["title"]}', body, "../", "jeux")

    def ecrit_jeu(self, out):
        if not self.jeu:
            return
        d = Path(out) / "jeux"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        (d / "index.html").write_text(self.page_jeu_index(), encoding="utf-8")
        for j in self.jeu["cfg"]["joueurs"]:
            (d / f'{j["slug"]}.html').write_text(self.page_jeu_joueur(j), encoding="utf-8")
        if jeumod.pieces(self.jeu["cfg"]):
            (d / "phrase.html").write_text(self.page_jeu_phrase(), encoding="utf-8")
            if self.jeu["st"].get("test"):  # aperçu complet, seulement en mode test
                (d / "phrase-demo.html").write_text(self.page_jeu_phrase(demo=True), encoding="utf-8")


def ecrit_apercu(site, out):
    """Aperçu privé du jeu (facultatif) : une erreur ici ne doit pas empêcher le site de se construire."""
    try:
        import apercu
        apercu.ecrit(site, out)
    except Exception as exc:
        print("aperçu du jeu impossible :", repr(exc), file=sys.stderr)


CSS_PDF = ("@page{size:A4;margin:16mm 15mm;@bottom-center{content:counter(page);font:9pt Nunito,sans-serif;color:#5a6b78}}"
           "body{font:10.5pt/1.45 Nunito,sans-serif;color:#1f2a33;margin:0}"
           "header{background:#d64545;color:#fff;padding:6mm 7mm;margin-bottom:6mm}h1,h2,h3{font-family:'Baloo 2',sans-serif;line-height:1.15}"
           "header h1{font-size:30pt;margin:0}header p{margin:0;text-transform:uppercase;letter-spacing:.14em;font-size:8.5pt}"
           ".titre{color:#1d3557;font-size:22pt;margin:0 0 2mm}.chapo{font-size:12pt}"
           "h3{background:#1d3557;color:#fff;font-size:13pt;padding:2mm 4mm;margin:7mm 0 3mm;break-after:avoid}"
           "blockquote{margin:0 0 4mm;border-left:2mm solid #f4b942;padding-left:4mm;break-inside:avoid}blockquote p{font:700 13pt 'Baloo 2';color:#1d3557;margin:0}"
           "cite{font:700 13pt Caveat,cursive;color:#d64545;font-style:normal}"
           ".photos figure{display:inline-block;vertical-align:top;width:47%;margin:0 1% 4mm;break-inside:avoid}.photos img{width:100%;max-height:105mm;object-fit:contain}"
           "figcaption{font:700 11pt Caveat,cursive;color:#1d3557}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jeu-seulement", action="store_true", help="ne reconstruit que les pages du jeu dans un site existant")
    args = ap.parse_args()
    here = Path(__file__).parent
    s = Site(args.data)
    out = Path(args.out)
    if args.jeu_seulement:
        s.ecrit_jeu(out)
        s.ecrit_archives(out)
        s.ecrit_voeux(out)
        ecrit_apercu(s, out)
        return
    if out.exists():
        shutil.rmtree(out)
    (out / "editions").mkdir(parents=True)
    shutil.copytree(here / "static", out / "assets")
    jours = s.jours_editions()
    pages = {"index.html": s.page_accueil(jours), "galerie.html": s.page_galerie(), "palmares.html": s.page_palmares()}
    for j in jours:
        pages[f"editions/{j}.html"] = s.page_edition(j, jours, "../")
    pdf = s.supplement_pdf()
    pages["kiosque.html"] = s.page_kiosque(jours, pdf)
    if s.collector:
        pages["collector.html"] = s.page_collector(pdf)
    for nom, contenu in pages.items():
        (out / nom).write_text(contenu, encoding="utf-8")
    media = Path(args.data) / "media"
    if media.exists():  # après les pages : les vignettes et le supplément viennent d'être fabriqués
        shutil.copytree(media, out / "media", ignore=shutil.ignore_patterns("supplement.html"))
    s.ecrit_jeu(out)
    s.ecrit_archives(out)
    s.ecrit_voeux(out)
    ecrit_apercu(s, out)
    report = {
        "items": len(s.items), "visibles": len(s.visible), "photos": len(s.medias()), "editions": len(jours), "articles": len(s.unes),
        "mis_de_cote": s.held_items, "retires": s.retired, "en_attente_de_revue": s.pending, "off_a_valider": len(s.off_attente),
    }
    (Path(args.data) / "build-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
