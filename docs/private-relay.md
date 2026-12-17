# Glovebox with a private phone hotspot and Proton Drive

This fork keeps the Tesla USB drive, snapshot manager and camera player. The additional services are optional. You need no phone app. A powered Pi keeps recording offline and copies footage when a saved Wi-Fi network can reach the VPN. If it never finds a usable connection, footage remains subject to the Pi's storage limits.

| Open | Purpose |
| --- | --- |
| [http://192.168.66.1/wifi/](http://192.168.66.1/wifi/) on the Pi hotspot | Scan, add, edit, prefer, connect and forget networks |
| [http://192.168.66.1/](http://192.168.66.1/) on the Pi hotspot | Guided setup, device controls, local recordings and routes |
| The container's private HTTPS address | Browse the Proton archive by date and category, play, download or seek on a map |

## Install the Pi application

Use a supported Raspberry Pi with a USB gadget port and Wi-Fi hardware supporting simultaneous client and access point interfaces. On a fresh Pi, start with Raspberry Pi OS Lite and SSH on a trusted connection, then follow the [upstream Debian installation](install.md#install-on-raspberry-pi-os-or-another-board) for the USB gadget, storage and services. Leave archiving disabled during setup. The upstream installer and prebuilt images do **not** include this fork's changes. Existing Glovebox installations can skip the base installation.

Build from this checkout on a development computer with Go 1.27. For 64-bit Raspberry Pi OS, run

```sh
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -trimpath -o glovebox-pi ./cmd/glovebox
```

For a 32-bit OS use `GOARCH=arm GOARM=6` instead of `GOARCH=arm64`. Match the installed userspace with `dpkg --print-architecture` (arm64 or armhf). Copy the matching binary as `glovebox-pi` and [enable-private-relay.sh](../scripts/enable-private-relay.sh) to the Pi. On the Pi, with recording stopped and the car parked, run

```sh
sudo cp -n /usr/local/bin/glovebox /usr/local/bin/glovebox.before-relay
sudo install -m 0755 glovebox-pi /usr/local/bin/glovebox.new
sudo mv /usr/local/bin/glovebox.new /usr/local/bin/glovebox
```

The service will pick up the new binary on restart. Keep `system.setup_network = true`. Set the Wi-Fi country for your location. Avoid running the upstream installer again over this binary. The in-app release checker targets this fork.

## Connect the Pi and container

1. Install [Tailscale on Linux](https://tailscale.com/download/linux) on both devices. Sign in with `sudo tailscale up`. Use kernel networking with a real `tailscale0` interface. Record each address with `tailscale ip -4`. Approve only the required devices and ports. You don't need an exit node, a public port forward or custom apartment router settings.
2. Follow the [Proxmox LXC guide](../tools/proton-relay/lxc/README.md) for the dedicated Debian guest, SMB encryption, Proton login, optional **50 GB** rolling Recent storage and private HTTPS viewer. The suggested allocation is 7 GB of staging and 2 GB for playback, plus OS space. Set actual volume limits. A fast uplink cannot guarantee that Proton accepts data at the same speed.
3. On the Pi, run `sudo bash enable-private-relay.sh SERVER_TAILSCALE_IPV4` with the real server IP. Enter a unique private hotspot password twice. This restarts Glovebox. The installer sets a systemd override in `/etc/systemd/system/glovebox.service.d/relay.conf` and saves the hotspot key in `/etc/glovebox/phone.key`. If the link drops during setup, reconnect to the private hotspot.
4. On your phone, join **Glovebox-XXXX-Private** in Wi-Fi settings. Stay connected if warned about no internet. Open [Wi-Fi](http://192.168.66.1/wifi/) in Safari. Use **Add network** for a hidden or out-of-range SSID. The password is required again for edits. Preferred networks get a higher NetworkManager autoconnect priority. A saved profile may connect automatically when the Pi is otherwise offline. WPA Personal and open networks are supported. Captive logins and enterprise authentication require other provisioning.
5. Tap **Settings** or the Glovebox logo. Configure SMB to the server's Tailscale IP, version **3.1.1**, share **Glovebox**, username **glovebox-pi**, the SMB password and an empty folder. Leave **Home check address** empty. Enable Saved, Sentry, Recent and **Include time at home** to include footage recorded whenever the VPN is reachable. Test, then save. The dashboard's archive success means the NAS accepted the file. Confirm verified cloud delivery separately in the relay journal.
6. Print the [hotspot label](phone-label.html) from your local checkout. Its QR code contains the settings address only. The network suffix can vary if the Wi-Fi adapter changes. The Pi shares one radio between the hotspot and Wi-Fi client. Channel changes, reboots and power loss can interrupt access. Rejoin the hotspot if needed. The USB port must supply power.

### How the VPN lock works

With `GLOVEBOX_TAILSCALE_IP` set, the archive service rejects other targets, non-SMB transports and custom reachability probes. Both the probe and transfer sockets bind to `tailscale0` on Linux. The relay requires the empty `.glovebox-relay` directory in the share and checks reported free space before copying. An unavailable VPN or low space delays backups. A Tailscale interface shown as up is not proof of connectivity to the NAS. Confirm using the setup connection test. Never expose SMB to the public internet. The dedicated LXC configuration also requires SMB3 encryption and filters the sender.

The phone dashboard runs over HTTP on the WPA2 hotspot. Use a unique strong password. Anyone on that hotspot can view recordings, control the Pi and potentially use its shared internet connection. The normal Glovebox listener accepts loopback clients only in private mode. This does not configure SSH or protect unrelated services on the Pi.

### Private website

Open the URL reported by `tailscale serve status` from a connected device. For access on a trusted LAN without a VPN client on the phone, you can instead put a LAN-only HTTPS reverse proxy on the guest. Route a private hostname to the guest, use a certificate trusted by your devices, restrict access to your own LAN, and forward to `127.0.0.1:8090`. Keep HTTP Basic authentication inside HTTPS. Avoid trusting a shared apartment network. The Pi's tunnel remains required for transfers in either case.

Browse by date and open the pin in a recording to [seek with OpenStreetMap](drive-map.md). Street labels need internet and permission. GPS tracks require embedded telemetry. Archive routes can download one camera per minute from Proton. The [playback cache](../tools/proton-relay/playback-cache.md) releases idle video and the [relay](../tools/proton-relay/README.md) deletes staged files only after verified upload. Failed transfers stay queued. SQLite stores file metadata and hashes. Keep footage volumes out of snapshots and backups if you want temporary files to disappear.

## Other installations

* For an existing Linux NAS, follow the [relay guide](../tools/proton-relay/README.md). Use a dedicated encrypted SMB3 share over Tailscale and create the marker directory. If also running the archive site, the [viewer service](../tools/proton-relay/lxc/glovebox-viewer.service) shows its paths and environment. Keep the relative layout of this checkout and install the helper and Python requirements.
* For the hotspot alone, put a single 12–63 character printable ASCII password without surrounding spaces in `glovebox-phone.txt` at the root of the Pi's boot partition. The fork imports and removes it on startup. Replace it and reboot to rotate the password. Invalid input disables dashboard access until corrected. This standalone option does not activate the VPN lock. Without the key or lock the original temporary open setup network still applies.
* To revert, disable archiving and disconnect from untrusted Wi-Fi first. Restore the saved binary, remove only the relay systemd override, run `sudo systemctl daemon-reload` and restart Glovebox. Upstream builds lack these VPN and dashboard restrictions. Reconfigure your target before re-enabling backups.

## Before trusting a real trip

Test with disposable recordings. Check the dashboard cannot be opened from the ordinary LAN. Confirm the Pi rejoins a second saved network. Disconnect Tailscale and verify uploads stop, then reconnect and verify the queue drains. Check the relay journal, download a matching original from Proton and compare hashes. Play a recording and check the marker, street labels, repeated passes and camera clock. Confirm idle playback files clear. These checks need real hardware and an authenticated account.
