#!/bin/bash
# Build / release Docker de Galadriel (sur le modèle de docker-release.sh de homelab-manager).
#   build         : image locale galadriel:latest pour l'architecture courante (aucun push)
#   release       : build +1 (X.Y.Z → X.Y.Z+1 : server/pyproject.toml, frontend/package.json) commitée « Release X.Y.Z »,
#                   build amd64 et push Docker Hub sur le canal dev (dev, X.Y.Z-dev, ref git), tag git vX.Y.Z
#                   — l'image X.Y.Z-dev contient exactement ce commit ; commit et tags poussés
#   release-minor : mineur +1, build remis à 0 (X.Y+1.0)
#   release-major : majeur +1, mineur et build remis à 0 (X+1.0.0)
#   promote       : prod : l'image X.Y.Z-dev (défaut : version courante, sinon PROMOTE_VERSION) est publiée telle quelle
#                   (sans rebuild, toutes architectures) sous X.Y.Z et latest, puis release GitHub vX.Y.Z (notes = section
#                   « Non publié » du CHANGELOG.md, renommée en version et commitée) ; confirmation demandée sauf YES=1
#   prune         : libère le disque : dist, anciennes images locales de galadriel (restent latest, dev et la version
#                   courante), images orphelines, cache buildx au-delà de CACHE_MAX (15GB par builder) (proposé aussi en fin de release, avec
#                   confirmation ; YES=1 l'accepte d'office)
#   direct        : contournement de Docker Hub : build amd64 sans identifiants (config Docker vide), image
#                   transférée par ssh au serveur (docker save | docker load), puis compose up du service.
#                   Rien n'est publié ni commité ; tags locaux dev et X.Y.Z-<ref git>.
#                   Variables : DEPLOY_SSH et DEPLOY_DIR (dossier du compose), obligatoires ; DEPLOY_SERVICE (galadriel),
#                   YES=1 (sans confirmation)
# Variables : DOCKER_USER (défaut mathmath350), PLATFORMS (défaut linux/amd64 ; linux/amd64,linux/arm64 pour y ajouter ARM)
set -e
cd "$(dirname "$0")"
# shellcheck source=tools/release-lib.sh
. tools/release-lib.sh

APP_NAME="galadriel"
DOCKER_USER=${DOCKER_USER:-"mathmath350"}
PLATFORMS=${PLATFORMS:-"linux/amd64"}
BUILDER="galadriel-builder"
SOURCE_URL="https://github.com/Mamath2000/galadriel"
action=${1:-build}

# cap_cache : ramène le cache de chaque builder sous CACHE_MAX, les couches les moins récemment utilisées d'abord.
# Une limite d'âge (until=…) ne suffit pas : BuildKit garde une vieille couche tant qu'une plus récente en dépend.
CACHE_MAX=${CACHE_MAX:-15GB}
cap_cache() {
    local builder
    for builder in default "$BUILDER"; do
        docker buildx inspect "$builder" >/dev/null 2>&1 || continue
        docker buildx prune -f --builder "$builder" --max-used-space "$CACHE_MAX" >/dev/null \
            || echo "⚠️  Cache du builder $builder non réduit"
    done
}

# prune_old : supprime les anciens artefacts de build (les erreurs sont ignorées : image en cours d'utilisation…)
prune_old() {
    echo "🧹 Nettoyage des anciens artefacts de build"
    rm -rf frontend/dist server/.pytest_cache server/.ruff_cache
    local keep
    keep=$(current_version)
    docker images --format '{{.Repository}}:{{.Tag}}' \
        | grep -E "^($DOCKER_USER/$APP_NAME|$APP_NAME)(:|$)" \
        | grep -Ev ":(latest|dev|local|$keep|$keep-dev|$keep-[0-9a-f]+)$" \
        | xargs -r docker rmi 2>/dev/null || true
    docker image prune -f >/dev/null 2>&1 || true
    cap_cache
    docker system df
}

# ask_prune : fin de release, nettoyage après confirmation (sans terminal et sans YES=1 : seul le cache buildx est réduit)
ask_prune() {
    cap_cache
    if [ "${YES:-}" != "1" ]; then
        [ -t 0 ] || { echo "⏸️  Nettoyage non lancé (pas de terminal) : bash docker-release.sh prune"; return 0; }
        read -r -p "Nettoyer les anciens artefacts de build (dist, anciennes images, cache buildx) ? [o/N] " answer
        case "$answer" in o|O|oui|y|Y) ;; *) echo "⏸️  Nettoyage ignoré (bash docker-release.sh prune)"; return 0 ;; esac
    fi
    prune_old
}

for cmd in docker git npm; do
    command -v $cmd >/dev/null 2>&1 || { echo "❌ $cmd est requis mais non installé."; exit 1; }
done

VERSION=$(current_version)
[ -n "$VERSION" ] || { echo "❌ version introuvable dans server/pyproject.toml"; exit 1; }

if [ "$action" = "prune" ]; then
    prune_old
    exit 0
fi

if [ "$action" = "build" ]; then
    docker build -t "$APP_NAME:latest" .
    echo "✅ Image locale $APP_NAME:latest construite (aucun push)"
    exit 0
fi

# publish_release TAG DÉPÔT ÉTAT options… : crée la release (ÉTAT none) ou publie la préversion (ÉTAT true)
publish_release() {
    local tag="$1" repo="$2" state="$3"
    shift 3
    if [ "$state" = "true" ]; then
        gh release edit "$tag" -R "$repo" --title "$tag" --prerelease=false --latest "$@"
    else
        gh release create "$tag" -R "$repo" --title "$tag" --verify-tag "$@"
    fi
}

# github_release VERSION : release GitHub vX.Y.Z (notes = section « Non publié » du CHANGELOG.md, renommée en
# version et commitée), sans bloquer en cas d'échec : l'image est déjà publiée. Le workflow « GalWin (Windows) » a créé
# une préversion avec l'installeur : elle devient la release, que GalWin propose alors comme mise à jour.
github_release() {
    local tag="v$1" repo prev notes day state
    repo=$(git remote get-url origin | sed -E 's#^(git@github.com:|https://github.com/)##; s#\.git$##')
    state=$(gh api "repos/$repo/releases/tags/$tag" --jq '.prerelease' 2>/dev/null || echo none)
    if [ "$state" = "false" ]; then
        echo "⚠️  Release GitHub $tag déjà existante, ignorée"
        return 0
    fi
    gh api "repos/$repo/releases/tags/$tag" --jq '.assets[].name' 2>/dev/null | grep -q '^GalWin-Setup-' \
        || echo "⚠️  Installeur de GalWin absent de $tag : le workflow « GalWin (Windows) » l'ajoutera en finissant (gh run list -R $repo)"
    prev=$(gh api "repos/$repo/releases" --jq '[.[] | select((.draft or .prerelease) | not)][0].tag_name // empty' 2>/dev/null || true)
    notes=$(awk '/^## Non publié/{f=1;next} /^## /{f=0} f' CHANGELOG.md | sed '/./,$!d')
    if [ -n "$notes" ]; then
        day=$(date +%F)
        awk -v v="$1" -v d="$day" '/^## Non publié/{print; print ""; print "## " v " - " d; next} {print}' CHANGELOG.md > CHANGELOG.md.tmp \
            && mv CHANGELOG.md.tmp CHANGELOG.md
        git commit -q -m "📝 Changelog $1" CHANGELOG.md && git push -q origin HEAD \
            || { echo "⚠️  Changelog $1 non commité/poussé : à faire à la main"; return 0; }
        echo "📌 CHANGELOG.md : « Non publié » devient $1 ($day)"
        printf '%s\n' "$notes" | publish_release "$tag" "$repo" "$state" --notes-file - \
            && echo "✅ Release GitHub $tag créée (notes : CHANGELOG)" \
            || echo "⚠️  Release GitHub $tag non créée : gh release create $tag -R $repo --generate-notes"
    else
        echo "⚠️  Section « Non publié » vide : notes générées par GitHub"
        # la préversion n'a rien d'autre que l'installeur : ses notes sont demandées à GitHub, puis posées
        gh api "repos/$repo/releases/generate-notes" -f tag_name="$tag" ${prev:+-f previous_tag_name="$prev"} --jq .body \
            | publish_release "$tag" "$repo" "$state" --notes-file - \
            && echo "✅ Release GitHub $tag créée (notes générées depuis ${prev:-le début})" \
            || echo "⚠️  Release GitHub $tag non créée : gh release create $tag -R $repo --generate-notes"
    fi
}

if [ "$action" = "promote" ]; then
    command -v gh >/dev/null 2>&1 || { echo "❌ gh est requis (release GitHub)."; exit 1; }
    docker buildx version >/dev/null 2>&1 || { echo "❌ docker buildx est requis."; exit 1; }
    docker info 2>/dev/null | grep -q Username || { echo "❌ Non connecté à Docker Hub (docker login)."; exit 1; }
    IMAGE="$DOCKER_USER/$APP_NAME"
    PROMOTE=${PROMOTE_VERSION:-$VERSION}
    docker buildx imagetools inspect "$IMAGE:$PROMOTE-dev" >/dev/null 2>&1 \
        || { echo "❌ $IMAGE:$PROMOTE-dev introuvable sur Docker Hub"; exit 1; }
    if docker buildx imagetools inspect "$IMAGE:$PROMOTE" >/dev/null 2>&1; then
        echo "❌ $IMAGE:$PROMOTE existe déjà en prod"
        exit 1
    fi
    git rev-parse -q --verify "refs/tags/v$PROMOTE" >/dev/null \
        && git ls-remote --exit-code --tags origin "refs/tags/v$PROMOTE" >/dev/null 2>&1 \
        || { echo "❌ Tag v$PROMOTE absent en local ou sur origin (créé par docker-release)"; exit 1; }
    echo "🚀 Promotion $IMAGE:$PROMOTE-dev → $PROMOTE, latest"
    if [ "${YES:-}" != "1" ]; then
        read -r -p "Publier $PROMOTE en prod (image publique) ? [o/N] " answer
        case "$answer" in o|O|oui|y|Y) ;; *) echo "Annulé"; exit 1 ;; esac
    fi
    # le manifeste multi-arch est recopié : mêmes images, mêmes labels que la dev testée
    docker buildx imagetools create -t "$IMAGE:$PROMOTE" -t "$IMAGE:latest" "$IMAGE:$PROMOTE-dev"
    echo "✅ $IMAGE:{$PROMOTE,latest} publiées"
    github_release "$PROMOTE"
    exit 0
fi

# Un arbre propre est exigé : l'image doit correspondre à un commit
require_clean_tree() {
    if [ -n "$(git status --porcelain)" ]; then
        echo "❌ Working directory non propre, commitez d'abord :"
        git status --short
        exit 1
    fi
}

if [ "$action" = "direct" ]; then
    DEPLOY_SSH=${DEPLOY_SSH:?hôte ssh du serveur requis}
    DEPLOY_DIR=${DEPLOY_DIR:?dossier du compose sur le serveur requis}
    DEPLOY_SERVICE=${DEPLOY_SERVICE:-"galadriel"}
    remote() { ssh "$DEPLOY_SSH" "sh -c '$1'"; }
    require_clean_tree
    GIT_REF=$(git rev-parse --short HEAD)
    IMAGE="$DOCKER_USER/$APP_NAME"
    TAG="$VERSION-$GIT_REF"
    TARGET="$DEPLOY_SSH:$DEPLOY_DIR (service $DEPLOY_SERVICE)"

    # config Docker vide : buildkit tire les images de base en anonyme, sans la session Docker Hub
    DOCKER_CONFIG=$(mktemp -d)
    export DOCKER_CONFIG
    trap 'rm -rf "$DOCKER_CONFIG"' EXIT
    echo "🔨 Build $IMAGE:$TAG (linux/amd64, sans identifiants Docker Hub)"
    docker buildx build \
        --builder default \
        --platform linux/amd64 \
        --label "org.opencontainers.image.version=$VERSION" \
        --label "org.opencontainers.image.revision=$GIT_REF" \
        --label "org.opencontainers.image.created=$(date -u +'%Y-%m-%dT%H:%M:%SZ')" \
        --label "org.opencontainers.image.source=$SOURCE_URL" \
        -t "$IMAGE:dev" \
        -t "$IMAGE:$TAG" \
        --load \
        .

    echo "📤 Transfert vers $TARGET"
    docker save "$IMAGE:dev" "$IMAGE:$TAG" | gzip -1 | remote "gunzip | docker load"

    if [ "${YES:-}" != "1" ]; then
        read -r -p "Recréer le service $DEPLOY_SERVICE sur $TARGET avec $IMAGE:$TAG ? [o/N] " answer
        case "$answer" in o|O|oui|y|Y) ;; *) echo "⏸️  Image chargée, service non redémarré (docker compose up -d $DEPLOY_SERVICE dans $DEPLOY_DIR)"; exit 0 ;; esac
    fi
    # tag de cette image dans le .env du serveur, comme make publish ; pas de pull : elle est chargée localement
    remote "cd $DEPLOY_DIR && if grep -q ^GALADRIEL_TAG= .env; then sed -i \"s/^GALADRIEL_TAG=.*/GALADRIEL_TAG=$TAG/\" .env; else { echo; echo GALADRIEL_TAG=$TAG; } >> .env; fi"
    remote "cd $DEPLOY_DIR && docker compose up -d --pull never $DEPLOY_SERVICE"
    sleep 5
    remote "cd $DEPLOY_DIR && docker compose ps $DEPLOY_SERVICE"
    # le conteneur doit tourner sur ce commit (label de révision ; les ID d'image changent selon le stockage)
    labels=$(remote "docker inspect --format {{.Config.Labels}} \$(cd $DEPLOY_DIR && docker compose ps -q $DEPLOY_SERVICE)")
    case "$labels" in *"org.opencontainers.image.revision:$GIT_REF"*) ;; *) echo "❌ Le conteneur ne tourne pas sur $IMAGE:$TAG"; exit 1 ;; esac
    echo "✅ $IMAGE:$TAG déployée sur $TARGET (non publiée sur Docker Hub)"
    echo "⚠️  Le .env du serveur est fixé sur ce tag, absent de Docker Hub ; make publish repasserait sur la version publiée : faire la release Docker Hub dès que possible."
    exit 0
fi

case "$action" in
    release|release-minor|release-major) ;;
    *) echo "Usage: $0 [build|prune|release|release-minor|release-major|promote|direct]"; exit 1 ;;
esac

docker buildx version >/dev/null 2>&1 || { echo "❌ docker buildx est requis."; exit 1; }
docker info 2>/dev/null | grep -q Username || { echo "❌ Non connecté à Docker Hub (docker login)."; exit 1; }
require_clean_tree

NEW_VERSION=$(next_version "$VERSION" "$action")
echo "📦 Version : $VERSION → $NEW_VERSION"

VERSION_FILES="server/pyproject.toml frontend/package.json frontend/package-lock.json"
trap 'echo "❌ Échec : version restaurée"; git checkout -- $VERSION_FILES' ERR
set_pyproject_version "$NEW_VERSION"
(cd frontend && npm version "$NEW_VERSION" --no-git-tag-version --allow-same-version >/dev/null)
git add $VERSION_FILES
git commit -q -m "🔖 Release $NEW_VERSION"
trap - ERR
trap 'echo "❌ Échec du build/push : annuler le commit de release avec  git reset --hard HEAD~1"' ERR
GIT_REF=$(git rev-parse --short HEAD)

# Un builder docker-container sait pousser l'image avec SBOM et provenance.
# amd64 seul par défaut : arm64 passerait par l'émulation QEMU (npm et pip compris), bien plus lente.
# SBOM et provenance attachés à l'image (docker buildx imagetools inspect <image> --format '{{json .SBOM}}') ;
# la promotion les recopie avec le manifeste.
docker buildx inspect "$BUILDER" >/dev/null 2>&1 || docker buildx create --name "$BUILDER" --driver docker-container >/dev/null

docker buildx build \
    --builder "$BUILDER" \
    --platform "$PLATFORMS" \
    --label "org.opencontainers.image.version=$NEW_VERSION" \
    --label "org.opencontainers.image.revision=$GIT_REF" \
    --label "org.opencontainers.image.created=$(date -u +'%Y-%m-%dT%H:%M:%SZ')" \
    --label "org.opencontainers.image.source=$SOURCE_URL" \
    -t "$DOCKER_USER/$APP_NAME:dev" \
    -t "$DOCKER_USER/$APP_NAME:$NEW_VERSION-dev" \
    -t "$DOCKER_USER/$APP_NAME:$GIT_REF" \
    --sbom=true \
    --provenance=mode=max \
    --push \
    .
git tag "v$NEW_VERSION"

echo "✅ Version $NEW_VERSION publiée en dev : $DOCKER_USER/$APP_NAME:{dev,$NEW_VERSION-dev,$GIT_REF} ($PLATFORMS)"
echo "   Serveur : make publish   ·   Prod : make docker-promote"
trap - ERR

# The image is out: the release commit and its tag go to GitHub. A failure here leaves the release as it is.
BRANCH=$(git rev-parse --abbrev-ref HEAD)
git push -q origin "$BRANCH" --tags \
    && echo "✅ Poussé : $BRANCH et tag v$NEW_VERSION" \
    || echo "⚠️  Push échoué : git push origin $BRANCH --tags"
ask_prune
