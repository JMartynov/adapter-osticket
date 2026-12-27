#!/bin/sh
# SPDX-License-Identifier: MIT
# Installs osTicket through its own installer before Apache starts, so that the installer is never
# reachable from outside the container. Then the setup folder is removed.
set -eu
web=/var/www/html
config="$web/include/ost-config.php"

fail() {
  echo "saf-stand: $1" >&2
  exit 1
}

if [ ! -e "$config" ]; then
  [ -d "$web/setup" ] || fail "no setup folder and no configuration"
  cp "$web/include/ost-sampleconfig.php" "$config"
  chown www-data "$config"

  setpriv --reuid=www-data --regid=www-data --clear-groups \
    php -S 127.0.0.1:8099 -t "$web" 2>/tmp/installer.log &
  server=$!
  # Passwords travel through private files, not through the process list.
  umask 077
  printf '%s' "$OST_ADMIN_PASSWORD" >/tmp/admin
  printf '%s' "$OST_DB_PASSWORD" >/tmp/db
  umask 022
  curl -fsS --retry 20 --retry-delay 1 --retry-connrefused -o /tmp/installer.html \
    -H "Host: 127.0.0.1:$OST_WEB_PORT" \
    --data-urlencode s=install \
    --data-urlencode name="Test Stand" \
    --data-urlencode email=support@example.org \
    --data-urlencode helpdesk_url="http://127.0.0.1:$OST_WEB_PORT/" \
    --data-urlencode lang_id=en_US \
    --data-urlencode timezone=UTC \
    --data-urlencode fname=Test \
    --data-urlencode lname=Admin \
    --data-urlencode admin_email=admin@example.org \
    --data-urlencode username="$OST_ADMIN_USER" \
    --data-urlencode passwd@/tmp/admin \
    --data-urlencode passwd2@/tmp/admin \
    --data-urlencode prefix=ost_ \
    --data-urlencode dbhost=db \
    --data-urlencode dbname=osticket \
    --data-urlencode dbuser=osticket \
    --data-urlencode dbpass@/tmp/db \
    http://127.0.0.1:8099/setup/install.php || true
  kill "$server"
  rm -f /tmp/admin /tmp/db

  if ! grep -q "define('OSTINSTALLED',TRUE)" "$config"; then
    cat /tmp/installer.log >&2
    sed -n 's/.*class="error"[^>]*>\([^<]*\)<.*/\1/p' /tmp/installer.html | grep . >&2 || true
    rm -f "$config"
    fail "the installation failed; remove the stand completely (stand.py down) and try again"
  fi
  cat /tmp/installer.log >&2
  rm -f /tmp/installer.log /tmp/installer.html
  # Two settings of the admin panel. "Verify Email Addresses" asks a DNS server, which the stand
  # cannot reach; the automatic answer for a new ticket is off after an installation.
  php -r '
    mysqli_report(MYSQLI_REPORT_ERROR | MYSQLI_REPORT_STRICT);
    $db = new mysqli("db", "osticket", getenv("OST_DB_PASSWORD"), "osticket");
    foreach (["verify_email_addrs" => 0, "ticket_autoresponder" => 1] as $key => $value) {
        $db->query("INSERT INTO ost_config (namespace, `key`, value) VALUES"
            . " (\"core\", \"$key\", \"$value\") ON DUPLICATE KEY UPDATE value = VALUES(value)");
    }
  ' || fail "the settings could not be changed"
  chown root:www-data "$config"
  chmod 640 "$config"
fi
rm -rf "$web/setup"
unset OST_ADMIN_PASSWORD OST_DB_PASSWORD
exec docker-php-entrypoint "$@"
