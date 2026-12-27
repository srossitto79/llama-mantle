#!/bin/bash
# Build a Strata cuda13 image from a release's signed engine packages, with upstream's own tools/docker/build.sh, when
# upstream has not published the image for that release yet. Holds the main engine and the shape engines named in
# STRATA_SHAPES (default: those of the live entries, Qwen4, Muse Glimmer and NemoChonk). Nothing is pushed.
# Without a release tag it builds the latest release.
# Packages are kept in STRATA_PKGS (default ~/strata-pkgs) so a rerun does not download them again.
# Run inside WSL from the repo root: bash docker/strata/build-image.sh [release-tag]
set -euo pipefail
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tag="${1:-}"
if [[ -z "$tag" ]]; then
    latest="$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/Niko1221/Strata/releases/latest)"
    tag="${latest##*/}"
    [[ "$tag" == v[0-9]* ]] || { echo "build-image.sh: cannot resolve the latest release, pass a tag" >&2; exit 1; }
fi
version="${tag#v}"
source_dir="${STRATA_SOURCE:-$project_dir/build/strata-source}"
image="${STRATA_IMAGE:-strata:$version-cuda13}"
shapes="${STRATA_SHAPES:-q4_lite glimmer nemochonk}"
pkgs="${STRATA_PKGS:-$HOME/strata-pkgs}"

if [[ ! -d "$source_dir/.git" ]]; then
    git clone --filter=blob:none --no-checkout https://github.com/Niko1221/Strata.git "$source_dir"
fi
git -C "$source_dir" fetch --depth 1 origin tag "$tag"
git -c core.filemode=false -C "$source_dir" checkout --quiet --force --detach "$tag"
# Upstream bug in 0.2.26, fixed by 0.2.44 (the sed then matches nothing): the verify stage copies only package_engine.py and binary_deps.py, but package_engine.py also
# imports lib_notices and elf_check from the same folder. Copy the whole folder.
sed -i 's|^COPY terminal-src/tools/packaging/package_engine.py terminal-src/tools/packaging/binary_deps.py /opt/strata/terminal/packaging/$|COPY terminal-src/tools/packaging/ /opt/strata/terminal/packaging/|' \
    "$source_dir/tools/docker/Dockerfile"

shape_args=()
for shape in $shapes; do shape_args+=(--shape "$shape"); done
mapfile -t folders < <(python3 "$project_dir/docker/strata/fetch-shape-engine.py" --strata-source "$source_dir" \
    --release-tag "$tag" --flavor cuda13 --out "$pkgs" "${shape_args[@]}")
[[ ${#folders[@]} -eq $((1 + ${#shape_args[@]} / 2)) ]] || { echo "build-image.sh: fetching the engine packages failed" >&2; exit 1; }
args=(--flavor cuda --engine "${folders[0]}" --tag "$image" --version "$version" --repo "$source_dir")
for line in "${folders[@]:1}"; do args+=(--shape-engine "$line"); done
sh "$source_dir/tools/docker/build.sh" "${args[@]}"
docker run --rm --entrypoint /opt/strata/terminal/bin/strata "$image" --version
