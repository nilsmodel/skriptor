#!/usr/bin/env bash
# Assemble the project website for GitHub Pages (.github/workflows/pages.yml).
#
# The pages, the stylesheet, the script and the self-hosted fonts live in site/;
# the screenshots and the logos are not kept twice in git but copied in from
# where the README and the app use them:
#   site/**                          -> <out>/
#   docs/img/*.png                   -> <out>/assets/img/
#   frontend/public/logo.svg         -> <out>/assets/logo.svg
#   frontend/public/logo-dark.svg    -> <out>/assets/logo-dark.svg
#
# Usage: scripts/build-site.sh [OUT]
#   Without OUT the site goes to _site/ in the repository (git-ignored), which is
#   replaced on every run. An OUT given as argument must not be empty, and must
#   not exist yet or be an empty directory; it is never deleted.
# A symbolic link among the sources stops the build: cp and the Pages upload
# follow links, so it would publish whatever file it points to.
# To look at it locally: python3 -m http.server -d _site 8000
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
sources=("$root/site" "$root/docs/img" "$root/frontend/public/logo.svg" "$root/frontend/public/logo-dark.svg")

if [ "$#" -gt 1 ]; then
  echo "usage: $0 [OUT]" >&2
  exit 2
elif [ "$#" -eq 1 ]; then
  out="$1"
  # An empty OUT (an unset variable, say) would put the site into /.
  if [ -z "$out" ]; then
    echo "build-site.sh: OUT must not be empty" >&2
    exit 2
  fi
  if [ -e "$out" ] && { [ ! -d "$out" ] || [ -n "$(ls -A -- "$out")" ]; }; then
    echo "build-site.sh: $out exists and is not an empty directory" >&2
    exit 1
  fi
fi

links="$(find "${sources[@]}" -type l)"
if [ -n "$links" ]; then
  printf 'build-site.sh: symbolic links are not published:\n%s\n' "$links" >&2
  exit 1
fi

if [ "$#" -eq 0 ]; then
  out="$root/_site"
  rm -rf -- "$out"
fi

mkdir -p -- "$out/assets/img"
cp -R -- "$root/site/." "$out/"
cp -- "$root"/docs/img/*.png "$out/assets/img/"
cp -- "$root/frontend/public/logo.svg" "$root/frontend/public/logo-dark.svg" "$out/assets/"

echo "build-site.sh: site assembled in $out"
