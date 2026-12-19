#!/bin/sh
set -eu
cd "$(dirname "$0")"
out="${1:-../konndcui_0.5.1_all.deb}"
stage="$(mktemp -d)"
chmod 0755 "$stage"
trap 'rm -rf "$stage"' EXIT HUP INT TERM
install -d "$stage/DEBIAN" "$stage/etc/pam.d" "$stage/usr/lib/konndcui" "$stage/usr/bin" "$stage/usr/sbin" "$stage/usr/share/doc/konndcui"
install -m 0644 packaging/control "$stage/DEBIAN/control"
install -m 0644 packaging/pam-konndcui "$stage/etc/pam.d/konndcui"
printf "%s\n" /etc/pam.d/konndcui > "$stage/DEBIAN/conffiles"
install -m 0755 packaging/prerm "$stage/DEBIAN/prerm"
install -m 0644 src/konndcui.py packaging/90-konndcui.conf "$stage/usr/lib/konndcui/"
install -m 0755 packaging/console "$stage/usr/lib/konndcui/console"
install -m 0755 packaging/konndcui "$stage/usr/bin/konndcui"
install -m 0755 packaging/konndcui-console "$stage/usr/sbin/konndcui-console"
install -m 0644 README.md README.pt-BR.md CHANGELOG.md LICENSE "$stage/usr/share/doc/konndcui/"
dpkg-deb --root-owner-group --build "$stage" "$out"
