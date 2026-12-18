#!/bin/sh
# Usage: check-release-tag.sh <tag> <main>
# Fails if the version in python/pyproject.toml is not in its normal form, if the
# tag is not "python-v" and that version, or if the commit that is checked out is
# not in main's own line of commits, such as one from the middle of a merged
# branch. Run it from the top folder of the repository.
#
# This finds mistakes. It cannot stop a person who can push tags, because a tag
# brings its own copy of this script and of the workflow. See docs/releasing.md.
set -eu

tag=$1
main=$2

version=$(python3 -c '
import tomllib
with open("python/pyproject.toml", "rb") as file:
    print(tomllib.load(file)["project"]["version"])
')

# The build puts the normal form into the names of its files, and release.yml
# finds them by the version in the tag.
n='(0|[1-9][0-9]*)'
if ! printf '%s\n' "$version" |
    grep -Eqx "$n(\.$n)*((a|b|rc)$n)?(\.post$n)?(\.dev$n)?"; then
    printf 'The version %s is not in its normal form, such as 0.1.0a2.\n' "$version"
    exit 1
fi
if [ "$tag" != "python-v$version" ]; then
    printf 'The tag is %s, but the version makes it python-v%s.\n' "$tag" "$version"
    exit 1
fi
commits=$(git rev-list --first-parent "$main")
if ! printf '%s\n' "$commits" | grep -Fxq "$(git rev-parse HEAD)"; then
    printf "The commit of %s is not in main's own line of commits.\n" "$tag"
    exit 1
fi
