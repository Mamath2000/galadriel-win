# Prototype J0 : fluidité de la mosaïque (GalWin, homelab#505)

Premier jalon de [GalWin](../../docs/galwin.md) : vérifier que le front React peut afficher une très grosse bibliothèque
de façon fluide, avant d'engager le reste. Ce dossier n'est pas du code de production.

## Contenu

| Fichier | Rôle |
|---|---|
| `fake_engine.py` | Moteur factice : imite `/api/library/photos` (pagination par curseur), les miniatures et l'état de connexion, sert le front construit. 50 000 photos, 300 miniatures WebP réparties. |
| `bench.py` | Chromium sans écran : fait défiler la grille jusqu'à N photos, puis mesure la page et un défilement continu. |
| `run_all.sh` | Lance `bench.py` pour la grille actuelle et la grille virtualisée à 5 000, 20 000 et 50 000 photos. |
| `../../frontend/src/library/VirtualGrid.tsx` | La grille à fenêtrage, branchée dans `PhotoGrid`. |

```bash
cd frontend && npx vite build --outDir /tmp/dist-virtual        # avec VirtualGrid
git stash && npx vite build --outDir /tmp/dist-base && git stash pop   # sans (grille d'origine)
pip install fastapi uvicorn pillow playwright
client/proto/run_all.sh /tmp/dist-base /tmp/dist-virtual
```

## Résultats

Chromium (Chrome for Testing 158) sans GPU, 2 cœurs, fenêtre 1600 × 900 ; écran `#/tag/1`, qui utilise `PhotoGrid`.
Défilement continu de 240 images à 900 px chacune, puis mesures. Les valeurs absolues sont pessimistes (rendu logiciel) ;
seule la comparaison a un sens.

| Photos chargées | Grille | Éléments dans la page | Mémoire JS | Tâches longues (nombre / durée) | Image la plus longue |
|---|---|---|---|---|---|
| 5 000 | actuelle | 20 066 | 21 Mo | 55 / 6,7 s | 1 000 ms |
| 5 000 | virtualisée | 579 | 6 Mo | 5 / 0,3 s | 250 ms |
| 20 000 | actuelle | 80 066 | 125 Mo | 190 / 19,3 s | 250 ms |
| 20 000 | virtualisée | 579 | 8 Mo | 4 / 0,3 s | 333 ms |
| 50 000 | actuelle | 200 066 | 362 Mo | 241 / 49,2 s | 500 ms |
| 50 000 | virtualisée | 579 | 14 Mo | 2 / 0,1 s | 500 ms |

Durée du chargement progressif jusqu'à 50 000 photos : 187 s pour la grille actuelle, 15 s pour la grille virtualisée (la
page ne s'alourdit plus à chaque page de résultats). Médiane d'une image pendant le défilement à 50 000 photos : 233 ms
contre 50 ms.

**Lecture** : la page ne contient plus que 579 éléments quelle que soit la taille de la bibliothèque, la mémoire reste
quasi constante et les tâches longues disparaissent. Le défilement n'est pas à 60 images par seconde (50 ms la médiane) : ce
test charge et décode 60 miniatures par image avec un rendu logiciel, ce qui coûte autant dans les deux versions.

## Ce que ce prototype ne prouve pas

- **Pas de WebView2 ni de Windows** : Chromium sans écran est proche (WebView2 est du Chromium) mais pas identique, et
  sans GPU. À refaire sur la machine cible.
- **Pas de vraies photos ni de vrai disque** : 300 miniatures se répètent, donc le cache disque et le décodage de 50 000
  fichiers distincts ne sont pas mesurés. La lecture de miniatures sur disque sera à mesurer avec le vrai moteur local.
- **Le chargement va jusqu'à 50 000 éléments en mémoire** (les objets des photos, pas les cases) : 14 Mo ici ; à surveiller
  avec de vraies données et à remplacer par un chargement par fenêtre si besoin.
- **Navigation au clavier (Tab)** : une case hors de l'écran n'existe pas dans la page. À traiter avant de généraliser.
- **Saut direct** (barre de défilement, « aller à 1987 ») : la hauteur de la grille croît avec les pages chargées, comme
  avant ; un saut à l'année demanderait un nombre total de photos par filtre.
- Seul `PhotoGrid` est concerné. La chronologie, les dossiers et l'atelier (`Mosaic.tsx`) ont leur propre mise en page.
