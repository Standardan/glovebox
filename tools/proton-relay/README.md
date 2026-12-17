# Relay a Glovebox archive to Proton Drive

For a dedicated guest with the private playback site, see [Proxmox LXC](lxc/README.md). The Pi's [VPN lock](../../docs/private-relay.md) requires Tailscale and the marker directory below. For the optional website and its tests install [the Python requirements](requirements.txt) into a virtual environment with `python3 -m pip install -r requirements.txt`. The relay itself uses the standard library.

This optional Linux job runs on your NAS. The Pi writes original files to a dedicated share. The NAS forwards them to Proton Drive and removes its staged copy after downloading the file back and comparing SHA-256 hashes. It never needs the phone or Proton credentials on the Pi.

**Plan for temporary storage and network traffic.** The NAS needs space for the queue plus a verification download of one file at a time. Every uploaded byte is downloaded again. Failed transfers stay on the NAS for retry. Exclude the staging directories from NAS backups, snapshots and recycle bins if you don't want footage retained there. Local receipt metadata and empty directories remain.

## 1. Prepare the NAS

Use Python 3.11+ with SQLite and the [official Proton Drive CLI](https://developer.proton.me/drive-cli) 0.9.x installed at `/usr/local/bin/proton-drive` (or set `--cli`). Run the job as a dedicated non-root account. The examples assume an existing `glovebox-relay` user and group with home `/var/lib/glovebox-relay`. Adjust paths and permissions for your NAS.

From this directory, run as administrator on the NAS

```sh
install -d /opt/glovebox-relay /srv/glovebox
install -m 0644 relay.py /opt/glovebox-relay/relay.py
install -d -o glovebox-relay -g glovebox-relay -m 0700 /srv/glovebox/private
install -d -o glovebox-relay -g glovebox-relay -m 0770 /srv/glovebox/inbox
```

* Keep both directories on the same **local filesystem** for atomic renames. Share only `inbox`. Give the Pi exclusive write access through a restricted NAS share. The relay needs read and rename access throughout the inbox, including new subdirectories. Disallow symlinks, other writers and nested mounts. Keep `private` inaccessible to share clients.
* Use Glovebox's existing SMB archive target with that share and an empty folder field. Enable Saved, Sentry and Recent. Enable `recent_at_home` if you also want Recent clips recorded while the archive is reachable. Glovebox strips the leading `TeslaCam/` and publishes the final filename after copying. The relay recognizes standard MP4 names, event thumbnails and `event.json`, including the optional `EncryptedClips/` prefix and dated Recent subfolders. It doesn't decrypt Tesla files.
* The Pi still needs a route to the NAS when it joins a known network. Use a private network or VPN. Keep SMB off the public internet. The Pi marks a clip archived **when the NAS receives it**. Its local archive state normally prevents reuploads after the relay clears the inbox. Monitor NAS job failures because the Pi cannot confirm the subsequent Proton transfer.

## 2. Authenticate and verify a small test

Use a dedicated empty folder in Proton Drive, separate from backups or personal files. Keep it exclusive to this relay. On a headless host, initialize `pass` and GPG for the relay account using [Proton's scheduled backup guide](https://developer.proton.me/drive-cli/guides/cron). Run these commands as that account, with the same home directory and credential store as the service. Create the remote folder once.

```sh
export PROTON_DRIVE_CREDENTIALS_STORE=pass
proton-drive auth login
proton-drive filesystem list /my-files
proton-drive filesystem create-folder /my-files Glovebox
cd /opt/glovebox-relay
python3 relay.py --root /srv/glovebox --remote /my-files/Glovebox
```

The last command only lists local candidates. It neither contacts Proton nor changes files. For a first live test, use an empty inbox with one disposable test clip named like `RecentClips/2026-05-04_07-08-09-front.mp4`. Wait at least two minutes after the file is closed, then run

```sh
python3 relay.py --root /srv/glovebox --remote /my-files/Glovebox --apply
```

Check the file in Proton Drive and confirm the local copy cleared before enabling normal archiving. The first successful connection binds the local database to the destination folder's UID. Use a separate root and separate Drive folder per vehicle.

## 3. Choose an upload schedule

### Always-on Linux container with 10 GB of data space

One possible allocation uses a **7 GB** dedicated filesystem at `/srv/glovebox`, a separate **2 GB** playback cache at `/playback` and **1 GB** for credentials, bounded logs and miscellaneous data. This example excludes the OS and container image. Set hard size limits on the NAS or hypervisor. Ordinary container bind mounts and named volumes don't impose these caps by themselves.

1. Persist `/srv/glovebox` across container replacements. Keep `inbox` and `private` on that same volume. Persist the relay account's home for its Proton session, GPG keys and credential store. Set `HOME` and `PROTON_DRIVE_CREDENTIALS_STORE=pass` as in the service file. Keep the container UID consistent with the NAS owner of `private`.
2. As the Pi's SMB share user, run `mkdir /srv/glovebox/inbox/.glovebox-relay` on the NAS. This **empty directory** tells this fork's SMB client to check reported space before sending each file and leave 2 GiB free for verification and housekeeping. Confirm the SMB server reports the actual limited volume size. Give this queue a dedicated filesystem or enforce a hard quota that SMB can report. Keep other writers out.
3. Run a single relay process using the command below. The example enables 50 GB Recent retention in Proton. Omit `--recent-gb 50` to keep every clip.

```sh
python3 /opt/glovebox-relay/relay.py --root /srv/glovebox --remote /my-files/Glovebox \
  --apply --watch-seconds 300 --reserve-mib 512 --max-pending-gb 4 --recent-gb 50
```

The relay probes the destination on startup, then checks locally every five minutes. Idle scans skip Proton. Errors delay retries by at least 15 minutes. The relay checks available space before upload and again before verification. Each download needs the size of a single file plus the configured reserve. A 2 GiB headroom with a 512 MiB reserve accommodates a file under 1.5 GiB with some room for metadata. For larger items increase headroom or mount a separate private filesystem at `/srv/glovebox/private/verification`.

`--max-pending-gb` limits the total size of files the relay claims into its private retry queue. It drains existing pending files first. It cannot cap incoming SMB writes, the receipt database, or the playback cache. If storage fills, transfers pause or fail and the Pi must reconnect to finish. Provision enough queue space for actual Wi-Fi sessions and check throughput. Frequent active transfers can trigger Proton throttling.

### Nightly alternative using systemd

The sample systemd timer runs once a night around 03:00 local time and catches up after downtime. Confirm noninteractive access to `pass` works under the service account. As administrator, from the directory containing the unit files

```sh
install -m 0644 glovebox-relay.service glovebox-relay.timer /etc/systemd/system/
systemctl daemon-reload
systemctl start glovebox-relay.service
journalctl -u glovebox-relay.service -n 30
systemctl enable --now glovebox-relay.timer
```

For NAS schedulers without systemd, schedule the same command shown under `ExecStart` with the same account and environment. A nonblocking lock prevents overlapping runs. Keep the journal private since filenames contain timestamps. Proton recommends daily or weekly backups and may throttle heavy traffic.

### Optional rolling 50 GB of Recent clips

By default no remote files are removed. Append `--recent-gb 50` to the service's `ExecStart` and reload systemd to enable retention. Change the number for a different budget in decimal GB. Only after a successful pass, the job moves oldest managed Recent videos to **Proton trash** by camera filename timestamp until their combined plaintext size is within the budget. It verifies identity, size and downloaded content again before trashing each file. The cutoff is per video, so the oldest minute can have fewer camera angles.

Saved and Sentry events are excluded. The relay tracks newly uploaded Recent files in `private/receipts.sqlite` even while the limit is disabled. It doesn't adopt pre-existing files, including a skipped upload after an interruption before recording its receipt. Those files and items missing from the database may put total usage above the target. **Trash can still count toward quota.** Review it yourself. The relay never permanently deletes Drive items or empties trash.

## Recovery and tests

* `private/pending` contains files claimed by atomic rename. The relay retries these before claiming a replacement with the same name. A same-name conflict with different bytes preserves both versions and returns an error. Inspect them and move the conflicting remote version aside if appropriate. Never discard the pending directory on a failed run.
* A failed pass skips retention. A single run exits nonzero and watch mode retries. Check disk space, quota, permissions, CLI version and login. The relay clears abandoned verification downloads on the next scan under the exclusive lock. Reserve `private/verification` entirely for this purpose.
* The local database retains relative paths, remote IDs, sizes and SHA-256 hashes for verified files. Protect it like other private metadata. The adapter uses Proton's [CLI command reference](https://developer.proton.me/drive-cli/reference) and [JSON output](https://developer.proton.me/drive-cli/guides/scripting) for folder creation, conflict handling, verification and trash receipts. Test after CLI upgrades. Run `python3 -m unittest -v` here for offline tests using simulated CLI responses.
