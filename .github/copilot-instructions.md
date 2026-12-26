# Galadriel : consignes pour Copilot

Recadrage, métadonnées EXIF/XMP, classement, consultation et partage de photos anciennes numérisées.
Back **FastAPI** (`server/`), front **React + Vite + TypeScript** (`frontend/`).

**Lire `CLAUDE.md` à la racine avant de coder** : il porte les principes du projet et s'applique aussi à toi.
La doc fonctionnelle est dans `docs/`.

## Méthode

1. **Comprendre** : lire l'issue en entier (`gh issue view <n> -R Mamath2000/homelab`, les issues ne sont pas dans ce
   dépôt) et les fichiers concernés. Issue inaccessible : s'arrêter et la demander, ne pas inventer son contenu.
2. **Planifier** : proposer un plan (lots, fichiers, approche, écarts entre l'issue et le code, questions), sans code,
   puis attendre l'accord.
3. **Un lot à la fois** : l'implémenter, le vérifier, le résumer, proposer le message de commit, s'arrêter.
4. **Demander** dès qu'un choix est structurant ou ambigu : architecture, dépendance, route, schéma, suppression de code,
   contradiction entre l'issue et la maquette. Ne pas contourner un obstacle en silence.

## Erreurs déjà commises, à ne pas reproduire

Relevées à la relecture de homelab#428 (galerie de partage) : `make check` passait, mais l'interface était inutilisable
et a dû être réécrite.

### Finir ce qu'on annonce

- **Reprendre la spécification case par case avant de conclure** et rendre la liste : fait, partiel, non fait. Des lots
  entiers manquaient (arborescence, fil d'Ariane, sous-dossiers, photos sans date, tiroir sur téléphone) sans le dire.
- **CHANGELOG et `docs/` ne décrivent que ce qui marche et a été essayé.** Ils annonçaient une galerie complète.
- **Essayer dans un navigateur** : toutes les miniatures étaient cassées, ce que ni `tsc`, ni pytest, ni le build ne
  pouvaient voir. Regarder aussi l'onglet réseau (adresses appelées, `401`, `404`).

### Réutiliser jusqu'au bout

- **Une abstraction créée doit être branchée partout.** Un client paramétrable avait été ajouté, mais `Tile` appelait
  toujours `/api/library`. Avant de réutiliser un composant, suivre tous ses appels d'API, liens et hooks, enfants compris
  (`grep` sur `library.`, `href(`, `useAuth`).
- **Ne pas réécrire une version appauvrie** d'un écran existant (visionneuse, mosaïque, années) : adapter l'existant.
  La copie avait perdu la pagination, précédente / suivante et le clavier.

### Comportements à ne pas oublier

- **Pagination** : les listes de l'API sont paginées par curseur `next`. Ne jamais se contenter de la première page :
  passer par `PhotoGrid` ou `usePager` (`library/pager.ts`), et essayer avec plus de 200 photos.
- **L'écran vient de l'adresse**, pas d'un `useState` initialisé une fois depuis elle. Une route déclarée dans un routeur
  doit être suivie : liens, rechargement, retour arrière, sous-adresses, `?photo=`.
- **Requêtes asynchrones** : une réponse en retard ne doit pas écraser l'écran courant (drapeau `live` dans l'effet).
- **Lire le code serveur avant de traiter ses erreurs**, ne pas les supposer : un mauvais mot de passe de partage répond
  `403 invalid_link`, pas `401 password_required`. Prévoir aussi `429` (`Retry-After`) et l'expiration en cours de visite.
- **Suivre le geste ou le comportement demandé** : le balayage devait changer de photo, il fermait la visionneuse.

### Ne pas masquer un problème

- **Ne jamais affaiblir un garde-fou pour faire taire une erreur.** `useAuth()` avait été modifié pour renvoyer un faux
  utilisateur hors `AuthGate` ; il doit continuer à lever une exception. Hors session : `useCanEdit()`.
- **Restriction d'accès ou de données** : vérifier chaque champ, y compris imbriqués (`folder.rel_path` restait renvoyé
  dans un partage), et écrire une assertion de test pour chacun.

## Périmètre

- Ne modifier que ce que le lot demande : ni refactoring, ni renommage, ni reformatage au passage. Un défaut vu hors
  périmètre se signale, il ne se corrige pas.
- Aucune nouvelle dépendance (npm ou Python) sans accord.
- Chercher l'existant avant de créer : composant, hook, classe CSS, fonction. Pas de copie d'un écran pour le varier.

## Code

- Interface, messages d'erreur, commentaires et docstrings **en français** ; identifiants en anglais, comme le code
  existant. Commentaires sobres : le pourquoi, pas la paraphrase.
- Python : ruff, lignes de 120 caractères, Python >= 3.11. TypeScript : `tsc` sans erreur, pas de `any`.
- Mise en forme comme les fichiers voisins : pas de fonctions ni de blocs JSX tassés sur une seule ligne.

## Back (`server/`)

- **Toute route est classée dans `app/auth/policy.py`**, sinon elle est refusée à tous et les tests échouent. Les droits
  et le périmètre de visibilité sont vérifiés par le serveur, sur chaque liste, miniature et image.
- Tests pytest pour tout changement de comportement ; client créé avec `authed(app)` (`tests/conftest.py`).
- Une photo est désignée par son `uid`, jamais par un chemin fourni par le client.
- Fichiers de la bibliothèque : modifications **uniquement** via `app/library/ops.py` et `app/library/writer.py` (avec
  journal, sous `writer.WRITE_LOCK`). Jamais d'écrasement d'un original.
- Changement de schéma : une migration Alembic (`make db-revision MSG="…"`, puis `make db-check`).
- L'atelier d'import travaille sur des fichiers JSON, pas sur des tables.

## Front (`frontend/src/`)

- **Les écrans de consultation servent aussi aux galeries de partage** (`gallery/`) : client d'API et liens viennent de
  `useSource()` (`library/source.tsx`). Jamais `library.*`, `href()` ou `/api/library` en dur dans du code réutilisé par un
  partage ; toute action de modification est masquée quand `share` est présent.
- Une galerie par lien secret s'affiche **sans session** : `useAuth()` n'y est pas disponible.
- Routage par le fragment `#` (`router.ts`, `gallery/routes.ts`) : le rechargement et le retour arrière doivent marcher.
  Le jeton d'un lien secret ne quitte jamais le fragment.
- Styles : variables et classes de `theme.css` ; CSS propre à un domaine dans son dossier. Thème sombre.
- **Toute la largeur de l'écran** : pas de `max-width` sur les écrans de travail ; vérifier à 390 px et en grand écran.
- Nettoyer au démontage : écouteurs, minuteurs, observateurs, réponses devenues obsolètes.
- Accessibilité comme l'existant : `aria-label` sur les boutons à icône, utilisable au clavier.

## Vérification

- `make check-server` (ruff, pytest) ou `make check-front` (`tsc`, build), selon ce qui change, passe avant de déclarer un lot
  terminé ; la CI refait ces tests à chaque push.
- `make check` ne dit rien du rendu et il n'y a **pas de tests front** : tout changement d'interface se vérifie dans un
  navigateur (`make dev`), à 390 px et en grand écran.
- Le compte rendu dit ce qui a été vérifié **et ce qui ne l'a pas été**. Ne jamais affirmer qu'une chose marche sans
  l'avoir essayée.
- `make help` liste les commandes ; préférer une cible du `Makefile` à une commande brute.

## Livraison

- Toute fonction livrée ajoute une entrée à la section « Non publié » de `CHANGELOG.md`, référencée `(homelab#N)`, et met
  à jour la page concernée de `docs/`.
- Message de commit en français, au format de l'historique (`type(domaine): …`), avec la référence `homelab#N`.
- Ne pas committer ni pousser sans accord. Ne jamais fermer une issue : la validation revient à l'utilisateur.
- Interdits : `make docker-release*`, `docker-promote`, `docker-direct`, `publish`.
- Ports figés dans `.env.local` : ne pas les passer en ligne de commande. Port déjà pris : s'arrêter et le signaler.
- Aucun secret ni photo réelle dans le dépôt (`data/`, `data-images/`, `.env` et `.env.local` restent hors git).
