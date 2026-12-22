#!/bin/bash
# Fonctions de version partagées par docker-release.sh (et testées par server/tests/test_release_tools.py).
# La version vit dans server/pyproject.toml (source unique) ; les releases l'alignent sur frontend/package.json.

# current_version [fichier] : version du projet, lue dans [project] de pyproject.toml
current_version() {
    sed -n 's/^version = "\(.*\)"/\1/p' "${1:-server/pyproject.toml}" | head -1
}

# next_version X.Y.Z (release|release-minor|release-major) : le build est incrémenté automatiquement
next_version() {
    local major minor patch
    IFS='.' read -r major minor patch <<< "$1"
    case "$2" in
        release-major) echo "$((major + 1)).0.0" ;;
        release-minor) echo "$major.$((minor + 1)).0" ;;
        *) echo "$major.$minor.$((patch + 1))" ;;
    esac
}

# set_pyproject_version X.Y.Z [fichier] : remplace la première ligne `version = "…"` (celle de [project]) ; échoue si absente
set_pyproject_version() {
    local file="${2:-server/pyproject.toml}"
    [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "version invalide : $1" >&2; return 1; }
    grep -q '^version = "' "$file" || { echo "pas de ligne version dans $file" >&2; return 1; }
    sed -i "0,/^version = \".*\"/s//version = \"$1\"/" "$file"
}
