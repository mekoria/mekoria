#!/usr/bin/env bash
# Runs a command, and fails if it or a process it starts opens a socket.
#
# strace sees the system calls, so native code counts, and so does an attempt
# whose error the program ignores. The command gets only HOME and PATH from the
# environment, because some libraries send nothing if a variable says that they
# run in CI. It needs HOME: to look up the home directory can take a socket.
#
# Usage: check-no-network.sh COMMAND [ARGUMENT...]
set -euo pipefail

log=$(mktemp)
trap 'rm -f "$log"' EXIT

trace() {
    strace --follow-forks --trace=socket --signal=none --quiet=all \
        --output="$log" env -i HOME="$HOME" PATH="$PATH" "$@"
}

# An empty log means something only if strace notices a socket here. `true` makes
# the shell start Python as a child process, which strace has to follow.
trace sh -c 'python3 -c "import socket; socket.socket().close()"; true'
if [ ! -s "$log" ]; then
    echo "strace did not notice a socket, so this check cannot work." >&2
    exit 1
fi
: >"$log"

status=0
trace "$@" || status=$?
if [ -s "$log" ]; then
    echo "This command opened a socket: $*" >&2
    cat "$log" >&2
    exit 1
fi
exit "$status"
