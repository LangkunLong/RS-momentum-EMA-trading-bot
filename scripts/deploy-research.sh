#!/bin/sh
# Activate a tested copy of the reviewed main revision in this Codex Cloud workspace.
set -eu
umask 077
cd "$(dirname "$0")/.."
sha=${1:?supply the full verified main commit SHA}
[ "$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')" = "$sha" ] || {
    echo "Refusing to deploy a revision other than fetched origin/main" >&2
    exit 1
}
root=/workspace/research-releases
mkdir -p "$root"
release=$(mktemp -d "$root/$sha.XXXXXXXX")
git init --quiet "$release/source"
git -C "$release/source" fetch --quiet --no-tags --depth=1 "$PWD" "$sha"
git -C "$release/source" checkout --quiet --detach "$sha"
mkdir "$release/home" "$release/tmp"
cd "$release/source"
env -i PATH="$PATH" HOME="$release/home" TMPDIR="$release/tmp" \
    HTTPS_PROXY="${HTTPS_PROXY:-}" HTTP_PROXY="${HTTP_PROXY:-}" NO_PROXY="${NO_PROXY:-}" \
    https_proxy="${https_proxy:-}" http_proxy="${http_proxy:-}" no_proxy="${no_proxy:-}" \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 sh scripts/setup-codex.sh
env -i PATH="$PATH" HOME="$release/home" TMPDIR="$release/tmp" sh -ec '
    for cli in price_volume_feedback.py price_volume_research.py price_volume_shadow.py; do
        .venv/bin/python "$cli" --help > /dev/null
    done
    .venv/bin/python -m scripts.verify
'
git diff --exit-code HEAD
printf '%s\n' "$sha" > "$release/REVISION"
ln -s "$release/source" "$release/next"
mv -Tf "$release/next" "$root/current"
printf 'Activated %s in %s/current\n' "$sha" "$root"
