# Galadriel

Recadrage, métadonnées EXIF/XMP et classement de photos anciennes numérisées avec un téléphone.
Back **FastAPI** (`server/`), front **React + Vite + TypeScript** (`frontend/`), client Windows **GalWin** (`client/`).
Licence PolyForm Noncommercial 1.0.0. Un seul dépôt (ex `galadriel`, devenu `galadriel-win`) ; issues dans `homelab`,
label `GALW`. Cadrage de GalWin : [docs/galwin.md](docs/galwin.md).

## GalWin (client Windows)

- **Le front est commun** au site et à GalWin : aucune branche de code dans `frontend/` ne dépend de GalWin, hors
  `frontend/src/library/hostWindow.ts` (pont `window.pywebview.api`, absent en navigateur).
- `server/` ne connaît pas `client/` ; `client/` utilise `server/app` comme bibliothèque (même code, processus local).
- Le propriétaire est le **seul écrivain** des fichiers de la bibliothèque depuis GalWin ; pas de synchronisation à
  l'aveugle (aperçu des changements avant publication).
- **Partages** (homelab#519) : ceux du serveur, jamais de la base du PC ; `frontend/src/shares/api.ts` passe toutes ses demandes par
  `ask()` (page ou pont `server_shares`), et un dossier du PC se retrouve sur le serveur par son identité, pas par son numéro.
- **Délier, relier** (homelab#518) : un dossier retiré de Syncthing puis redéclaré oublie les suppressions. Ne jamais retirer ni redéclarer
  un dossier `galadriel.*` hors de `link.py` / `relink.py`, ni écrire `station.json` avant la reprise ; dans le doute, ne rien ranger sur le serveur.
- Code portable Windows : renommer, remplacer, supprimer via `app/fsutil.py` (nouvelle tentative sur un fichier ouvert) ;
  fichiers texte avec `encoding="utf-8"` ; noms de fichiers donnés à exiftool en UTF-8 ; noms de groupe validés par
  `service.safe_group` (noms réservés Windows refusés). `client/poc/selftest.py` doit rester sans échec sous Windows.

## Développement

Application personnelle, pas un produit : **aller au plus simple**, les raccourcis sont permis tant que les photos ne risquent rien.

- **Travailler directement sur `main`**, sans branche ni PR. Deux clones, dev-hub (Debian) et le poste Windows (`W:\galadriel-win`), qui ne
  se synchronisent que par git : `git pull --ff-only` avant de commencer ; si le dépôt a divergé, s'arrêter et demander.
- **Mise au point = ni push ni CI** : tant qu'on ajuste une fonction avec l'utilisateur, tout reste sur le poste (le push lance la CI ; ne pas
  la lancer à la main non plus). Commit et push une seule fois, quand l'utilisateur dit que la mise au point est finie.
- **Ne modifier et ne tester que le nécessaire** : lancer les tests du code touché. Ne pas attendre la CI, ne pas demander à
  l'utilisateur de lancer `make check`, `check.ps1` ou `selftest.ps1`, ni de vérifier sur l'autre machine. Rien à tester pour la doc.
- La CI teste à chaque push ce qui a changé (Linux) ; tout, Windows compris, pour une release (tag `v*`) ou à la main
  (`gh workflow run ci.yml`), utile après un gros changement de GalWin ou de la synchro.
- En local : `make check-server` / `make check-front` sur dev-hub ; `client\check.ps1` sous Windows (ce qui a changé ; `-All` : tout), sans `make`.
- Docker, releases et accès ssh au serveur : sur dev-hub seulement (`make docker-*`, `make publish`).
- Sessions cloud, sans exiftool : 3 échecs et 39 erreurs d'exiftool y sont attendus, à ne pas corriger.
- Ne jamais commiter de données ni de rapports (`selftest-report.json`, `selftest-server.log`, `%LOCALAPPDATA%\GalWin*`,
  `tools/`, `.venv/`). Le front construit (`frontend/dist`) n'est pas versionné : le construire avant `client\poc\run.ps1`.
- `W:\Nos Photos` est la bibliothèque réelle de l'utilisateur : ne jamais y écrire depuis un test ou un script ; les tests
  utilisent un dossier temporaire.

## Principes

- **Non destructif** : les originaux ne sont jamais modifiés ni écrasés. L'ouverture d'un lot les **déplace** de la boîte
  d'arrivée (`inbox/` de l'instance) vers l'atelier (`atelier/`), sans écraser (renommage en cas de conflit).
  L'exécution du plan écrit les JPEG finaux dans `library/<YYYY>/<YYYY-MM-DD - Label>/` et déplace les originaux,
  RAW compris, ainsi que les JSON dans `archive/`. Ces dossiers sont ceux de `InstancePaths`
  (racines `GALADRIEL_INSTANCES`, `GALADRIEL_INBOX`, `GALADRIEL_ARCHIVES`, un sous-dossier `<id>/` chacune ; `GALADRIEL_DATA`, racine unique, pour GalWin seulement).
- **Vidéos** (`app/video.py`, [docs/bibliotheque.md](docs/bibliotheque.md#vidéos)) : fichier jamais modifié ni converti, informations dans le XMP annexe ;
  à l'export elle est déplacée dans la bibliothèque, sans copie en archive. Pas de ffmpeg : l'image vient d'OpenCV.
- Les coins de recadrage sont **normalisés (0..1)**, ordre HG, HD, BD, BG ; l'image entière = pas de coins.
  `crop_ratio` verrouille un cadre rectangulaire (1:1, 4:3, 3:2 ou 16:9) ; dans ce mode, on déplace ou redimensionne
  le cadre sans déformer sa proportion.
- L'EXIF d'origine est **effacé** (`exiftool -all=`, seules les métadonnées saisies sont écrites) ou **conservé**, selon l'option
  du groupe, qui reste attachée à chaque photo.
- Le nom de groupe vient de l'utilisateur : toujours le passer par `service.safe_group` (pas de `..`).
- **Atelier d'import = fichiers, pas de tables** (`app/atelier/`, `InstancePaths.atelier`) : un JSON à côté de chaque photo,
  `plan.json` pour les groupes ; un JSON illisible est signalé, jamais écrasé ; écriture atomique. La base reste un index
  reconstructible de la bibliothèque. Groupe = `<YYYY>/<YYYY-MM-DD - Label>` (`xx` si mois / jour inconnu ; nom et année obligatoires
  à l'export seulement). **Toute photo est dans un groupe, mise de côté ou en attente** (`Plan.waiting`, homelab#485, #491 ; `Plan.source_of` : son groupe, ou celui qu'elle a quitté) : lire le plan avec
  `Atelier.settled_plan()`, le modifier avec `arrange()` ; date, lieu, tags et EXIF d'une photo passent par `atelier/values.py`.
  Retouche commencée (homelab#490) : EXIF et cadre figés, et les photos ne s'échangent qu'entre groupes entièrement validés ; toute route qui
  déplace des photos ou modifie un groupe passe par `check_move()` / `check_open()` (`atelier/api.py`, `409`).
- **Personnes** (`app/people/`, moteur local seulement, [docs/personnes.md](docs/personnes.md)) : `state/people/people.db` est un travail humain,
  jamais reconstruit ni vidé ; toute modification passe par `Store.action()` (annulable), et les tags des photos sont déduits de cet état
  (`_write_names`), jamais écrits directement. Aucun nom écrit sans confirmation, aucune photo envoyée hors du PC.
- **Doublons** (`app/duplicates/`, moteur local seulement, homelab#515, [docs/doublons.md](docs/doublons.md)) : `state/duplicates/prints.db` se recalcule,
  `refused.db` (« Pas un doublon ») est un travail humain, jamais effacé ; jamais de suppression automatique. Les tests n'ont pas le modèle (`NoPrint`, `conftest.py`).
- **Toute route de l'API est classée dans `server/app/auth/policy.py`** (public, session, shared, reader,
  operator, owner) : une route non classée est refusée à tout le monde, propriétaire compris, et `tests/test_auth_policy.py` échoue. Les droits
  sont vérifiés par le serveur ; l'interface ne fait que masquer. Les tests créent leur client avec `authed(app)` (`conftest.py`).
- **Double authentification et clés d'accès** (homelab#419, [docs/comptes.md](docs/comptes.md#double-authentification)) : une session en attente
  (`stage` `totp` / `enroll`) est refusée par `session_user()`, jamais route par route ; toute connexion finit par `SignIn` (`auth/twofactor_api.py`),
  tout mot de passe redemandé par `confirm_password()` (essais limités), tout mot de passe défini par `_password_set()`. Rien de tout cela dans le moteur
  local (`editor`) ni la console. `cryptography` et `webauthn` (extra `server`) s'importent dans la fonction qui s'en sert, jamais en tête de module.
  `GALADRIEL_TOTP_KEY` n'est jamais en base, dans un log ni donnée à la console.
- **La console (`app/console/`) est une autre application**, jamais publiée derrière le proxy : autre port, autre cookie, ses
  gestionnaires (`Manager`) ne sont pas des comptes d'instance. Toute route y demande une session, sauf celles de `PUBLIC`.
  Elle montre des tailles et des nombres, jamais une photo ni un nom de fichier ; Galadriel ne sert rien d'elle (deux builds
  Vite, `dist/` et `dist-console/`).
- **Seule la console envoie les e-mails** (`app/mail/`, homelab#458) : Galadriel dépose avec `mail.queue.enqueue`, dans la
  transaction de l'appelant, et ne reçoit aucun réglage SMTP : compte SMTP et clé de Syncthing sont dans
  `GALADRIEL_CONSOLE_SECRETS`, monté dans la console seulement, jamais dans la base commune ni renvoyés par l'API. Jamais de lien, de jeton ni de texte rédigé dans la table
  `mail` ; l'adresse des liens vient de l'écran Réglages de la console (sinon `GALADRIEL_PUBLIC_URL`), jamais d'une requête.
- Les photos sont identifiées par un hash de leur chemin relatif, jamais par un chemin fourni par le client.
- Les **écrans de consultation servent aussi aux galeries de partage** (`frontend/src/gallery/`) : ils prennent leur
  client d'API et leurs liens de `useSource()` (`library/source.tsx`), jamais `library.*` ni `href()` en dur ; toute
  action de modification est masquée quand `share` est présent.
- **Toute modification de fichiers de la bibliothèque passe par `app/library/ops.py`** (homelab#421-423) : jamais
  d'écrasement (lien dur puis suppression), journal d'intention écrit avant chaque pas, index mis à jour sur place dans la
  même transaction que le statut, annulation simulée avant d'être jouée, suppression vers `.galadriel/corbeille/` (`library/trash.py` ; dans GalWin, rien n'expire : seul le propriétaire vide la corbeille, et le scan y inscrit ce qui a disparu). Les
  écritures de métadonnées (`library/writer.py`) reçoivent un `journal` pour être annulables. Sous `writer.write_lock(library)`, un verrou par bibliothèque.
- **Multi-instance** ([docs/architecture.md](docs/architecture.md), homelab#416) : instances étanches, le partage est le
  seul pont. Tout ce qui travaille sur une photothèque est porté par `app/instance.py` (`Instance`) ; **un chemin de
  fichier d'une instance se lit dans `InstancePaths`, jamais dans `Settings`**. Trois bases (commune `core`, `geo`,
  `instance`), un arbre Alembic chacune ; pas d'instance par défaut (la créer dans la console).
- **Une application FastAPI par instance** (`app/hub.py`, `app/instance_app.py`, homelab#459) : toute route qui touche une
  photothèque va dans `instance_app.py` et ne reçoit que les objets de son instance ; `main.py` n'a que la connexion, les
  sessions et l'ouverture d'un lien secret. Pas d'état global partagé entre instances. `tests/test_isolation.py` parcourt
  toutes les routes : ajouter un corps valide dans `bodies()` pour chaque nouvelle écriture. Un partage est désigné par son
  identifiant public (`Share.uid`), jamais par `Share.id`.

## Conception de l'interface

- **Exploiter toute la largeur de l'écran** : pas de colonne centrée à largeur plafonnée (`max-width`) sur les écrans de travail.
  En vue large, répartir le contenu en colonnes (ex. Trier et grouper : groupe affiché | autres groupes du lot), repli sur une colonne en vue étroite.
- **Aucune boîte native du navigateur** (`confirm()`, `alert()`, `prompt()`) : une confirmation passe par `askConfirm()` (`frontend/src/confirm.tsx`) ;
  un champ refusé (`required`, `pattern`, `min`…) affiche son message dessous tout seul (`fieldErrors.ts`).

## Commandes

`make help` liste tout. `make install`, `make dev` (Galadriel et console : API + interface), `make demo` (scans fictifs), `make check` (lint + tests + build).
Back : venv `server/.venv`, ruff (format + règles) et pytest. Front : `tsc` et vite.
`exiftool` doit être installé ; les tests d'export sont ignorés sans lui.

## Release

Sur le modèle de homelab-manager : `make docker-release[-minor|-major]` (build multi-arch, push Docker Hub canal dev, tag),
`make docker-promote` (X.Y.Z et latest, release GitHub depuis `CHANGELOG.md`), `make publish` (serveur de `.env.local`, `DEPLOY_SSH` / `DEPLOY_DIR` : récupère
l'image `X.Y.Z-dev`, la fixe dans le `.env` du serveur et relance la stack ; `TAG=` pour une autre version, compose jamais épinglé par empreinte). La version est dans `server/pyproject.toml` (source unique). Toute fonction
livrée ajoute une entrée à la section « Non publié » de `CHANGELOG.md`, avec sa référence `(homelab#N)`. Ces commandes
demandent `docker login` et l'accès ssh au serveur : elles se lancent depuis le poste de dev, pas depuis une session cloud.

## Ports

Les ports (API 8000, interface 5173, console 8010 et 5174) sont figés dans `.env.local` (gitignoré, `override`) : ne jamais les passer en ligne
de commande à `make dev` / `make start`. Si un port est déjà utilisé, s'arrêter, indiquer quel processus l'occupe
(`ss -ltnp`) et demander à l'utilisateur plutôt que d'en prendre un autre.
