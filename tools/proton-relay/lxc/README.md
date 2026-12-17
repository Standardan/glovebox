# Dedicated Proxmox LXC for Glovebox

Use a fresh, **unprivileged Debian 13 amd64 container** with systemd. These templates are for a single Pi and a single Proton account. The Pi sends clips to the container over Tailscale and encrypted SMB3. The container uploads and verifies originals through Proton's CLI. A private website streams archived footage on demand.

The installer configures only this guest. It checks prerequisites, creates local accounts, installs the Python app, and prompts for two separate passwords. You sign in to Tailscale and Proton yourself. Never run the installer on the hypervisor or on an existing Samba server.

## 1. Prepare the guest

* In Proxmox, give the stopped container access to **Resources → Add → Device Passthrough → `/dev/net/tun`** and start it. See [Tailscale's LXC instructions](https://tailscale.com/docs/features/containers/lxc/lxc-unprivileged). Kernel networking and nftables inside the container are required. Leave the container unprivileged.
* Attach two new, empty mount points. Use about 7 GB at `/srv/glovebox` for the queue and private metadata, and 2 GB at `/playback` for the temporary viewer cache. These are data volumes. Allow separate room for Debian, packages, logs and credentials on the root disk. Exclude the data volumes from host backup and snapshot jobs if recordings must stay transient. Losing the queue destroys pending transfers and the local retention ledger.
* Install [Tailscale](https://tailscale.com/download/linux) and sign in on the guest and Pi. Limit tailnet grants to the Pi reaching this guest on TCP 445 and authorized viewers reaching TCP 443. Remove broader matching permissions where appropriate. Keep key expiry in mind for unattended use. Only the Pi-to-server connection uses this tunnel. The relay connects to Proton over the guest's normal internet path.
* In the guest, confirm `test -c /dev/net/tun`, `tailscale status`, `tailscale ip -4` and `ip -4 address show dev tailscale0` all work. Record the **Pi's** and **container's** distinct Tailscale IPv4 addresses. The Pi must appear in the guest's peer list.

Run the following as root **in the fresh guest**. Mask the stock Samba daemons before package installation so the distribution's default share configuration never starts.

```sh
systemctl mask smbd.service nmbd.service samba-ad-dc.service
apt-get update
apt-get install --no-install-recommends samba samba-common-bin nftables iproute2 \
    python3 python3-venv ca-certificates pass gnupg
```

Install the [official Proton Drive CLI](https://developer.proton.me/drive-cli) 0.9.x at `/usr/local/bin/proton-drive`. Install the Linux amd64 `clip-telemetry` helper at `/usr/local/bin/clip-telemetry`. Both executables should be root-owned, mode 0755. To build the helper on a Go development machine from the fork's root, run

```sh
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o clip-telemetry ./cmd/clip-telemetry
```

Copy a trusted checkout to the guest, including `internal/web/ui` and `tools/proton-relay`. From its root, run the following with the **Pi's** tailnet IP, replacing the example address.

```sh
bash tools/proton-relay/lxc/install.sh 100.101.102.103
```

The first prompt sets the Pi's SMB password. The second sets the website password for username `glovebox`. Use at least 16 printable ASCII characters without spaces. Neither password is a Proton credential. The script is intended for one initial setup. It refuses to replace an existing installation.

## 2. Sign in and start the services

Run the [headless Proton setup](https://developer.proton.me/drive-cli/guides/cron) under the relay account. The host needs an unattended GPG key for `pass`. Keep the guest root disk and its backups private. Enter a shell as the service account, initialize the key and password store as described in that guide, then authenticate.

```sh
runuser -u glovebox-relay -- env HOME=/var/lib/glovebox-relay PROTON_DRIVE_CREDENTIALS_STORE=pass /bin/bash
cd "$HOME"
# Initialize GPG and pass here, following Proton's guide.
proton-drive auth login
proton-drive filesystem list /my-files
proton-drive filesystem create-folder /my-files Glovebox
exit
```

Use a dedicated Drive folder, separate from server backups. Create it only once. To opt into **50 GB of rolling Recent clips**, run the following as guest root. Skip this command to keep all uploads.

```sh
printf '%s\n' 'RETENTION="--recent-gb 50"' > /etc/glovebox/retention
```

The [relay guide](../README.md) explains verification, receipts, failures and trash usage. Saved and Sentry events are excluded from rolling retention. Old managed Recent clips go to Proton trash and can still count toward storage. The relay polls locally every 60 seconds and backs off on errors.

```sh
systemctl enable --now glovebox-smb.service glovebox-relay.service glovebox-viewer.service
systemctl status glovebox-smb glovebox-relay glovebox-viewer
ss -ltnp | grep -E ':(445|8090) '
nft list table inet glovebox_smb
tailscale serve --bg 8090
tailscale serve status
```

Verify that only the guest's Tailscale IPv4 address listens on 445, and only `127.0.0.1` listens on 8090. Use the private HTTPS URL from [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve) and sign in as `glovebox`. Serve may prompt for HTTPS enablement. Alternatively use an authenticated HTTPS reverse proxy on the same guest pointing to `http://127.0.0.1:8090`. Keep the listener private. Never expose ports 445 or 8090 publicly.

## 3. Point the Pi at the encrypted inbox

With this fork installed, park the car and pause recording. On the **Pi**, run [enable-private-relay.sh](../../../scripts/enable-private-relay.sh) as root with the **container's Tailscale IPv4**. For example, `sudo bash scripts/enable-private-relay.sh 100.101.102.104` sets up the private hotspot and pins the SMB destination outside the editable dashboard. Replace the example IP with the real guest address.

In Glovebox, use SMB with that guest IP as server, share `Glovebox`, folder empty, username `glovebox-pi`, the SMB password, and version `3.1.1` or `3.0`. Leave the custom reachability address empty. Enable Saved, Sentry and Recent as desired. Check the home recording setting if the VPN makes the NAS reachable on every known Wi-Fi network.

Samba binds to the checked tailnet address, requires [SMB encryption](https://www.samba.org/samba/docs/current/man-html/smb.conf.5.html) and restricts access to the Pi. A dedicated nftables input chain also blocks other interfaces, addresses and IPv6 on TCP 445. Keep the stock Samba services masked. The service checks the TUN device, peer, route, configured IP and firewall before listening. If the Pi or guest is re-enrolled with a new address, review the new identity, update the addresses in `/etc/glovebox/smb.conf`, `/etc/glovebox/smb.nft` and `/etc/systemd/system/glovebox-smb.service`, then reload systemd and restart `glovebox-smb`.

Test with disposable footage first. Check `smbstatus` during a transfer for SMB3 encryption. Verify a connection from a LAN address or another tailnet device fails. Inspect `journalctl -u glovebox-relay -n 50` for verified releases. Confirm playback via HTTPS and that the NAS queue drains. The Pi's archive state confirms receipt by the NAS only.

To change the SMB password use `smbpasswd -c /etc/glovebox/smb.conf -a glovebox-pi`. To recover from a failed viewer password prompt or rotate it, write the new viewer password as one line in `/etc/glovebox/viewer-password`, owned by `root:glovebox-relay` with mode 0640, then restart `glovebox-viewer`. Restart `glovebox-relay` after changing retention settings.
