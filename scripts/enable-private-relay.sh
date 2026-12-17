#!/bin/bash
# Run locally on the installed Pi with the car safely parked and recording paused.
set -euo pipefail
umask 077
fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $EUID == 0 && $# == 1 ]] || fail 'Usage as root: bash enable-private-relay.sh NAS_TAILSCALE_IPV4'
export LC_ALL=C
peer=$1
[[ $peer =~ ^100\.([0-9]{2,3})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})$ ]] ||
    fail 'Use the server Tailscale IPv4 address.'
[[ $peer != 100.0* ]] && (( BASH_REMATCH[1] >= 64 && BASH_REMATCH[1] <= 127 && BASH_REMATCH[2] <= 255 && BASH_REMATCH[3] <= 255 )) ||
    fail 'Address outside the Tailscale range.'
grep -aq GLOVEBOX_TAILSCALE_IP /usr/local/bin/glovebox ||
    fail 'Install this fork before enabling the VPN lock.'
ip link show tailscale0 >/dev/null || fail 'Install and authenticate Tailscale first.'
tailscale ip -4
ip -4 route get "$peer" | grep -qw tailscale0 || fail 'No VPN route to the server.'
[[ ! -e /boot/firmware/glovebox-phone.txt ]] || fail 'Remove the pending boot password before using this installer.'
read -rs -p 'New private hotspot password (12-63 printable ASCII characters): ' key
printf '\n'
[[ $key =~ ^[[:graph:]][[:print:]]{10,61}[[:graph:]]$ ]] || fail 'Invalid hotspot password.'
read -rs -p 'Repeat password: ' again
printf '\n'
[[ $key == "$again" ]] || fail 'Passwords differ.'
install -d /etc/glovebox /etc/systemd/system/glovebox.service.d
passfile=$(mktemp /etc/glovebox/.phone.XXXXXXXX)
trap 'rm -f -- "$passfile"' EXIT
printf '%s' "$key" > "$passfile"
unset key again
mv -f "$passfile" /etc/glovebox/phone.key
printf '[Unit]\nWants=tailscaled.service\n[Service]\nEnvironment=GLOVEBOX_TAILSCALE_IP=%s\n' "$peer" \
    > /etc/systemd/system/glovebox.service.d/relay.conf
systemctl daemon-reload
systemctl restart glovebox.service
printf 'Join Glovebox-XXXX-Private and visit http://192.168.66.1/wifi/\n'
printf 'Use the dashboard to configure SMB 3.1.1, server %s, share Glovebox.\n' "$peer"
