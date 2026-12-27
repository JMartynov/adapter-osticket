#!/bin/sh
# SPDX-License-Identifier: MIT
# Compares the installed osTicket with the official archive. Prints every difference and exits
# with 1; exits with 2 if the comparison itself failed. Expected and not reported: the
# configuration file, the removed setup folder and our read-only plugin folder.
set -u
fail() {
  echo "check_core: $1" >&2
  exit 2
}
work="$(mktemp -d)" || fail "no temporary folder"
trap 'rm -rf "$work"' EXIT
sha256sum --check --quiet /opt/osticket/SHA256SUM >&2 || fail "the archive in the image was changed"
php /opt/osticket/extract.php /opt/osticket/osticket.zip "$work" || fail "cannot unpack the archive"
diff --recursive --brief "$work/upload" /var/www/html >"$work/differences"
[ $? -le 1 ] || fail "diff could not compare all files"
grep -v -x \
  -e "Only in $work/upload: setup" \
  -e "Only in /var/www/html/include: ost-config.php" \
  -e "Only in /var/www/html/include/plugins: ai-bridge" "$work/differences"
case $? in
  0) exit 1 ;; # unexpected differences were printed
  1) exit 0 ;;
  *) fail "cannot read the result" ;;
esac
