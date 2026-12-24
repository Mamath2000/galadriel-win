"""Console « Gestion des instances » (homelab#457) : application à part, jamais exposée derrière le proxy.

- `app.py` : l'application web (`python -m app.console serve`), sur son propre port ;
- `tls.py` : son certificat HTTPS, créé et renouvelé tout seul ;
- `managers.py` : les gestionnaires, distincts des comptes des instances ;
- `hosting.py` : ce que fait la console (créer, renommer, mesurer, réinitialiser), commun au web et à la ligne de
  commande ;
- `__main__.py` : la ligne de commande, `python -m app.console`.
"""
