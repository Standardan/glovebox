#!/bin/bash
# Run only in a new, dedicated Debian guest after the README prerequisites.
set -euo pipefail
export LC_ALL=C
umask 022
die() { printf '%s\n' "$*" >&2; exit 1; }
[[ $EUID == 0 && $# == 1 ]] || die 'Usage as root: bash install.sh PI_TAILSCALE_IPV4'
[[ $(systemd-detect-virt --container) == lxc ]] || die 'Run in the guest, never on the Proxmox host.'
lxc=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$lxc/../../.." && pwd)
pi=$1
server=$(python3 "$lxc/check-tailnet.py" "$pi")
for disk in /srv/glovebox /playback; do
    mountpoint -q "$disk" || die "Mount a dedicated guest volume at $disk first."
    [[ -z $(find "$disk" -mindepth 1 -maxdepth 1 ! -name lost+found -print -quit) ]] ||
        die "Use a fresh volume at $disk."
done
for service in smbd nmbd samba-ad-dc; do
    [[ $(systemctl is-enabled "$service.service" || true) == masked ]] ||
        die "Mask $service before setup."
    if systemctl is-active --quiet "$service.service"; then die "$service is active."; fi
done
for binary in /usr/local/bin/{proton-drive,clip-telemetry} /usr/sbin/{nft,smbd} /usr/bin/testparm; do
    [[ -x $binary ]] || die "Missing $binary"
done
for path in /etc/glovebox /opt/glovebox /etc/systemd/system/glovebox-{smb,relay,viewer}.service; do
    [[ ! -e $path && ! -L $path ]] || die "$path exists. Review existing setup manually."
done
for user in glovebox-pi glovebox-relay; do
    if getent passwd "$user" >/dev/null; then die "$user already exists."; fi
done
if getent group glovebox-inbox >/dev/null; then die 'glovebox-inbox already exists.'; fi

render() { sed -e "s/@PI@/$pi/g" -e "s/@SERVER@/$server/g" "$lxc/$1.in"; }
render smb.nft | nft --check --file -
install -d /opt/glovebox/tools/proton-relay /opt/glovebox/internal/web/ui /etc/glovebox
install -m 0644 "$lxc/check-tailnet.py" /opt/glovebox/
install -m 0644 "$lxc/../"{relay,library,archive_web}.py /opt/glovebox/tools/proton-relay/
install -m 0644 "$repo/internal/web/ui/"*.{html,js,css,svg} /opt/glovebox/internal/web/ui/
python3 -m venv /opt/glovebox/venv
/opt/glovebox/venv/bin/python -m pip install --no-cache-dir Werkzeug==3.1.9 waitress==3.0.2

groupadd --system glovebox-inbox
useradd --system --no-create-home --gid glovebox-inbox --shell /usr/sbin/nologin glovebox-pi
useradd --system --user-group --create-home --home-dir /var/lib/glovebox-relay \
    --shell /usr/sbin/nologin glovebox-relay
chmod 0700 /var/lib/glovebox-relay
chmod 0755 /srv/glovebox
install -d -o glovebox-pi -g glovebox-inbox -m 2770 /srv/glovebox/inbox{,/.glovebox-relay}
install -d -o glovebox-relay -g glovebox-relay -m 0700 /srv/glovebox/private /playback
render smb.conf > /etc/glovebox/smb.conf
render smb.nft > /etc/glovebox/smb.nft
testparm -s /etc/glovebox/smb.conf
render glovebox-smb.service > /etc/systemd/system/glovebox-smb.service
install -m 0644 "$lxc"/glovebox-{relay,viewer}.service /etc/systemd/system/
systemctl daemon-reload

printf 'Set a unique SMB password for the Pi.\n'
smbpasswd -c /etc/glovebox/smb.conf -a glovebox-pi
read -r -s -p 'Separate viewer password (16+ printable ASCII, no spaces): ' password
printf '\n'
[[ $password =~ ^[[:graph:]]{16,}$ ]] || die 'Invalid password. See the manual password step.'
install -o root -g glovebox-relay -m 0640 /dev/null /etc/glovebox/viewer-password
printf '%s\n' "$password" > /etc/glovebox/viewer-password
unset password
printf 'Installed. Authenticate Proton Drive before starting services. SMB server IP: %s\n' "$server"
