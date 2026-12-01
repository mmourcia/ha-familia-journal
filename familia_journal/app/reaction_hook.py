#!/usr/bin/env python3
"""Reçoit les événements « message.reaction » de WAHA et les range dans reactions.jsonl (une ligne par réaction).
Usage : reaction_hook.py <fichier.jsonl> [port] [identifiant du groupe]
Ne conserve que : message visé, emoji, auteur (moi ou autre), instant. Rien d'autre n'est écrit."""
import hashlib
import http.server
import json
import os
import sys
import time

import rubriques

try:
    import jeu
except Exception:  # le jeu est facultatif
    jeu = None
try:
    import mot_secret
except Exception:  # facultatif aussi
    mot_secret = None

OUT = sys.argv[1]
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8099
GROUP = sys.argv[3] if len(sys.argv) > 3 else ""
JEU_GROUP = os.environ.get("JEU_GROUP_ID", "")  # groupe où se joue le jeu de piste (vide : jeu désactivé)


def note_off(d):
    """Un « #off » envoyé en message privé : on garde le texte et l'instant, jamais l'expéditeur."""
    p = d.get("payload") or {}
    de, body = str(p.get("from") or ""), str(p.get("body") or "").strip()
    if d.get("event") != "message.any" or p.get("fromMe") or not de.endswith(("@c.us", "@lid", "@s.whatsapp.net")):
        return
    if not body.startswith("#") or rubriques.commande(body)[0] != "off":
        return
    line = {"id": hashlib.sha1(str(p.get("id")).encode()).hexdigest()[:12], "ts": p.get("timestamp") or int(time.time()),
            "text": body[:2000]}
    with open(os.path.join(os.path.dirname(OUT) or ".", "off.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.startswith("/gagne") and jeu:
            # Page de la phrase du trésor (derrière le mot de passe du site, via nginx)
            try:
                n = min(int(self.headers.get("content-length", 0)), 4000)
                rep = jeu.action_gagne(json.loads(self.rfile.read(n) or b"{}"))
            except Exception as exc:
                print("jeu : phrase ignorée", repr(exc), file=sys.stderr, flush=True)
                rep = {"ok": False}
            data = json.dumps(rep).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        try:
            n = min(int(self.headers.get("content-length", 0)), 200_000)
            d = json.loads(self.rfile.read(n) or b"{}")
            p = d.get("payload") or {}
            if jeu:
                jeu.sur_evenement(d)
            if mot_secret:
                mot_secret.sur_evenement(d)
            note_off(d)
            r = p.get("reaction") or {}
            if d.get("event") == "message.reaction" and r.get("messageId") and (not GROUP or p.get("from") == GROUP):
                line = {"ts": p.get("timestamp") or int(d.get("timestamp", 0)) // 1000, "mid": r["messageId"],
                        "emoji": r.get("text") or "", "moi": bool(p.get("fromMe")), "par": p.get("participant") or ""}
                with open(OUT, "a", encoding="utf-8") as f:
                    f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except Exception as exc:
            print("réaction ignorée :", repr(exc), file=sys.stderr, flush=True)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
