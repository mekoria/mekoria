#!/bin/sh
# Usage: check-dco.sh <base> <head>
# Fails if a commit in base..head, merge commits included, has no
# Signed-off-by trailer that matches the commit's author. Also fails if git
# cannot list the commits.
#
# GitHub Actions reads workflow commands from a step's output: a line that
# starts with "::", or "##[" anywhere in a line. A commit's author chooses its
# subject and author name, and this script prints both. Three things keep
# them from running a command:
# - Under GitHub Actions, the script turns workflow commands off for as long
#   as it runs, with a random token that the commit cannot know.
# - Messages are printed with printf, not echo. Some shells' echo turns a
#   backslash-n into a new line.
# - Control characters, carriage return included, are removed from what is
#   printed, so the text cannot start a new line.
set -eu

# Prints its argument on one line, without control characters.
say() {
    printf '%s' "$1" | LC_ALL=C tr -d '\000-\037\177'
    printf '\n'
}

token=
if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    token=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
    printf '::stop-commands::%s\n' "$token"
fi

# Turns workflow commands back on and exits with the given status.
finish() {
    if [ -n "$token" ]; then
        printf '::%s::\n' "$token"
    fi
    exit "$1"
}

base=$1
head=$2

if ! commits=$(git rev-list "$base..$head"); then
    say "Cannot list the commits in $base..$head."
    finish 1
fi

fail=0
for commit in $commits; do
    author=$(git show -s --format='%an <%ae>' "$commit")
    if ! git show -s --format='%(trailers:key=Signed-off-by,valueonly)' "$commit" |
        grep -Fxq -- "$author"; then
        subject=$(git show -s --format='%h %s' "$commit")
        say "Missing 'Signed-off-by: $author' on $subject"
        fail=1
    fi
done

if [ "$fail" -ne 0 ]; then
    say "Sign off with 'git commit -s'. See CONTRIBUTING.md."
fi
finish "$fail"
