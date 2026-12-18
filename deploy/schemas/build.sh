#!/bin/sh
# Collects the JSON Schema files in public/, each at the path of its $id.
#
# A published version of the spec comes from its tag, such as spec-v0.1, so its
# files never change. The version of the current commit is a draft until it has
# a tag, and its files can change with each deployment.
set -eu

cd "$(dirname "$0")/../.."
rm -rf deploy/schemas/public/
site=https://mekoria.dev

fail() {
    echo "$1" >&2
    exit 1
}

# Copies the schemas of a commit to the directory of a version.
collect() {
    out=deploy/schemas/public/spec/$2/schema
    names=$(git ls-tree --name-only "$1:spec/schema")
    [ -n "$names" ] || fail "$1 has no schemas."
    mkdir -p "$out"
    for name in $names; do
        git show "$1:spec/schema/$name" >"$out/$name"
        grep -Fq "\"\$id\": \"$site/spec/$2/schema/$name\"" "$out/$name" ||
            fail "The \$id of $name in $1 is not its address in $2."
    done
    echo "$2 from $1"
}

[ -z "$(git status --porcelain -- spec/schema)" ] ||
    fail "spec/schema has changes that are not committed."
for tag in $(git tag --list 'spec-v*'); do
    collect "$tag" "${tag#spec-}"
done
current=$(sed -n "s|.*\"\$id\": \"$site/spec/\(v[0-9.]*\)/.*|\1|p" spec/schema/common.schema.json)
[ -n "$current" ] || fail "common.schema.json does not say its version."
if [ ! -d "deploy/schemas/public/spec/$current" ]; then
    collect HEAD "$current"
    echo "$current is a draft: there is no tag spec-$current."
fi

# A web page of another site can read the files too.
printf '/spec/*\n  Access-Control-Allow-Origin: *\n' >deploy/schemas/public/_headers
