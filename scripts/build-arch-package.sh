#!/usr/bin/env bash
# Package the checked-out commit using the stable Arch recipe's build steps.
set -euo pipefail

destination=$(realpath -m -- "${1:?Pass a package destination directory}")
mkdir -p -- "$destination"
cd "$(git rev-parse --show-toplevel)"
commit=$(git rev-parse HEAD)
version=$(git show "$commit:src/clipforge/__init__.py" | sed -nE 's/^__version__ = "([0-9]+\.[0-9]+\.[0-9]+)"$/\1/p')
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
export SOURCE_DATE_EPOCH
SOURCE_DATE_EPOCH=$(git show -s --format=%ct "$commit")
build_dir=$(mktemp -d)
trap 'rm -rf -- "$build_dir"' EXIT
archive="personal-clipforge-$version.tar.gz"
git archive --format=tar.gz --prefix="Personal_ClipForge-$version/" \
    --output="$build_dir/$archive" "$commit"
checksum=$(sha256sum "$build_dir/$archive")
git show "$commit:PKGBUILD" | sed -e "s/^pkgver=.*/pkgver=$version/" \
    -e "s/^source=.*/source=('$archive')/" \
    -e "s/^sha256sums=.*/sha256sums=('${checksum%% *}')/" > "$build_dir/PKGBUILD"
cd "$build_dir"
PKGDEST="$destination" makepkg --noconfirm
