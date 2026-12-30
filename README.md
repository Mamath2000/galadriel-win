# Galadriel

> *Le miroir de Galadriel montre ce qui fut.*

Galadriel aide à numériser de vieilles photos papier avec un téléphone : on photographie (en RAW si on veut),
Galadriel **redresse et recadre**, **efface l'EXIF de la numérisation**, **injecte la vraie date / le lieu / la description**,
puis **range par groupe dans des répertoires** que PhotoPrism ou Nextcloud indexent. Les photos prises avec le téléphone
passent par le même atelier, en gardant leur EXIF.

![Explorer : la bibliothèque par décennie et par année](docs/img/explorer.webp)

![Retoucher : le cadre posé sur un tirage photographié de travers](docs/img/atelier-retoucher.webp)

## Dépôt

| Dossier | Contenu |
|---|---|
| `server/` | Serveur FastAPI (atelier, bibliothèque, partages, console) |
| `frontend/` | Interface React, **commune** au site et à GalWin |
| `client/` | GalWin, client Windows : lanceur, test de compatibilité (`client/poc/`), mesures (`client/proto/`) |
| `docs/` | Documentation (GalWin : [docs/galwin.md](docs/galwin.md)) |

Essai de GalWin sous Windows : `client\poc\setup.ps1`, puis `client\poc\selftest.ps1` et `client\poc\run.ps1`.

## Fonctionnement

```
Téléphone ──Syncthing──► boîte d'arrivée ──► atelier (trier et grouper, retoucher, exporter)
                                           │ exécution du plan
                                           ├──► bibliothèque <année>/<groupe>/*.jpg ──► PhotoPrism / Nextcloud
                                           └──► archives (originaux, RAW, JSON)
```

- **Atelier** : les lots déposés dans la boîte d'arrivée sont triés et groupés en mosaïque (sens, ordre, mise de côté), retouchés photo par photo (cadre, couleurs, tags), puis les groupes validés sont complétés avant exécution du plan.
- **Rendu** : recadrage libre ou à proportion fixe, rotation, noir et blanc et développement des RAW pris en charge.
- **Métadonnées** : l'EXIF d'origine est effacé (numérisations) ou conservé (photos du téléphone), au choix de chaque groupe ; date, lieu, description et tags sont écrits en XMP puis relus.
- **Bibliothèque** : les JPEG finaux sont numérotés selon l'ordre du groupe et indexés directement.
- **Archive** : originaux (RAW compris) et JSON sont déplacés après export ; les originaux ne sont jamais modifiés.
- **Formats** : JPG/PNG/TIFF et RAW pris en charge apparaissent dans la file.
  Les RAW sont développés avec LibRaw (`rawpy`) ; les DNG du Galaxy S25 (« Linear Raw » compressé en JPEG XL, que LibRaw ne lit pas)
  sont décodés par `imagecodecs` puis développés (balance des blancs et matrice du DNG). En dernier recours, l'aperçu JPEG intégré est utilisé et l'interface le signale.
- **Recadrage** : détection automatique des bords (OpenCV), 4 poignées pour corriger, redressement de perspective.

## Démarrage rapide

Dans un dossier du serveur, avec `compose.sample.yml` et `.env.example` du dépôt :

```bash
cp compose.sample.yml docker-compose.yml
cp .env.example .env                       # PUID / PGID et emplacements
mkdir -p data instances inbox archives secrets syncthing  # avant le premier démarrage, sinon Docker les crée pour root
docker compose up -d                       # https://<serveur>:8010 (réseau local seulement) : gestionnaire puis instance
```

Détails : [Installation](docs/installation.md).

Il n'y a pas d'instance par défaut : la console crée l'instance et son propriétaire, dont le mot de passe temporaire
n'est affiché qu'une fois. Galadriel sert toutes les instances, étanches entre elles : chacun se connecte à la même
adresse et arrive dans la sienne.

L'interface est sur le port 8000. Synchro du téléphone (facultative, **Syncthing-Fork** sur Android) : [Syncthing et téléphone](docs/syncthing.md).

## Développement

Prérequis : Python ≥ 3.11, Node.js ≥ 22, `exiftool` (`sudo apt install libimage-exiftool-perl`), GNU Make.

```bash
make install                              # venv Python (server/.venv) + npm ci
make dev                                  # console http://localhost:5174, Galadriel http://localhost:5173 ; Ctrl-C arrête tout
# dans la console : créer le gestionnaire, puis une instance (« essai ») et son propriétaire
echo 'INSTANCE := essai' >> .env.local    # instance visée par make demo / scan / db-*
make demo                                 # 3 scans fictifs dans sa boîte d'arrivée (ou vos propres scans, DNG compris)
```

L'API écoute sur le port 8000 et l'interface sur le 5173. Pour les changer, créez un `.env.local` (gitignoré) :

```make
override PORT := 8000
override WEB_PORT := 5173
```

`make help` liste toutes les commandes (`start`, `stop`, `logs`, `fmt`, `lint`, `test`, `build`, `check`, `docker-build`).
`make check` (lint + tests + build) est ce que doit lancer la CI.

## Feuille de route

- [x] Atelier d'import, vérification, regroupement et exécution du plan
- [x] Réglages du développement RAW (balance des blancs, exposition)
- [x] Galerie / diaporama (alternative à piGallery2)
- [x] Authentification

## Licence

[PolyForm Noncommercial 1.0.0](LICENSE) : le code peut être lu, exécuté, modifié et forké librement,
**sauf pour un usage commercial**. Pour une licence commerciale, contactez l'auteur.

Les coordonnées des lieux viennent de [GeoNames](https://www.geonames.org/) (CC BY 4.0), téléchargé une fois depuis GalWin, puis utilisé hors ligne.
