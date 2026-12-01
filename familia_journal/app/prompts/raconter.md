Passe « raconter ».

1. Lis `todo.json` : `billets_a_ecrire` (un billet par message à commande) et `unes_a_ecrire` (la une de chaque journée
   terminée, avec tous ses `elements`), `unes_existantes`. Lis `famille.md` s'il existe.
2. Ouvre les photos dont tu parles ou que tu envisages en couverture (chemin `media`).
3. Écris chaque billet, puis chaque une, en suivant les sections « Les billets » et « La une » de `CLAUDE.md`.
4. Si un élément porte `consignes_proprietaire` ou `consigne_proprietaire`, applique-les.
5. Écris `patch.json` au format de la passe « raconter » : `billets` et `unes`.

S'il n'y a rien à écrire, écris `{"billets": {}, "unes": {}}` dans `patch.json`.
