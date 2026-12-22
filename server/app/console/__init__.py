"""Console « Gestion des instances » (homelab#457) : application à part, jamais exposée derrière le proxy.

- `app.py` : l'application web (`uvicorn app.console.app:create_app --factory`), sur son propre port ;
- `managers.py` : les gestionnaires, distincts des comptes des instances ;
- `hosting.py` : ce que fait la console (créer, renommer, mesurer, réinitialiser), commun au web et à la ligne de
  commande ;
- `__main__.py` : la ligne de commande, `python -m app.console`.
"""
