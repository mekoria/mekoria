#!/usr/bin/env bash
# Runs a command while a Dovecot server of its own listens on 127.0.0.1:1143.
#
# Every user has the password `secret` and an empty mailbox. The server marks the
# folder `Sent` as the one for sent mail, if the user makes one. The configuration is
# for Dovecot 2.3, which Ubuntu 24.04 has: version 2.4 has other settings.
#
# Usage: check-dovecot.sh COMMAND [ARGUMENT...]
set -euo pipefail

directory=$(mktemp -d)
settings="$directory/dovecot.conf"
cat >"$settings" <<EOF
base_dir = $directory/run
instance_name = check
log_path = $directory/log
protocols = imap
listen = 127.0.0.1
ssl = no
mail_location = maildir:~/mail
first_valid_uid = 1
service imap-login {
  inet_listener imap {
    port = 1143
  }
  inet_listener imaps {
    port = 0
  }
}
passdb {
  driver = static
  args = password=secret
}
userdb {
  driver = static
  args = uid=$(id -u) gid=$(id -g) home=$directory/users/%u
}
namespace inbox {
  inbox = yes
  mailbox Sent {
    special_use = \Sent
  }
}
EOF
mkdir "$directory/users"
# The processes for the login run as another user, and have to reach their directory.
chmod 755 "$directory"

stop() {
    status=$?
    sudo doveadm -c "$settings" stop || true
    if [ "$status" != 0 ] && [ -e "$directory/log" ]; then
        sudo cat "$directory/log" >&2
    fi
    sudo rm -rf "$directory"
    exit "$status"
}
trap stop EXIT

sudo dovecot -c "$settings"
"$@"
