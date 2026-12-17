# Browsing an archive in Proton Drive

The viewer keeps an index on the NAS and downloads a recording when you play it, request its route, or save it. Browsing the event list only reads metadata. The viewer uses the relay's Proton login and dedicated Drive folder. It only issues `info`, `list` and `download` commands.

## How the index stays current

The first listing walks the existing Saved, Sentry and Recent folders, including older recordings that predate the relay. On a large archive, this can take several minutes or longer. You can build the index before starting the web server. It includes standard event files, both flat and date-grouped Recent clips and the optional `EncryptedClips/` tree. The web viewer skips encrypted recordings because it cannot decrypt them.

The NAS persists paths, file identifiers, sizes and available SHA-256 digests in `private/catalog.sqlite`. Treat this database as private because the paths contain recording times. After the initial scan the viewer checks the destination and imports changes from `private/receipts.sqlite` on the next listing after five minutes. This covers new verified uploads and the relay's rolling retention without listing every event folder again. Both databases must refer to the same Proton folder. Keep one private directory per vehicle.

For recordings added, moved or deleted directly in Proton Drive, stop the viewer and run a full refresh as its service account. Use the same paths, CLI environment and login as the web service. For example, from the relay tools directory in the viewer environment, run

```sh
python3 archive_web.py --refresh --root /srv/glovebox --remote /my-files/Glovebox --cache /playback
```

Restart the viewer afterward. A failed listing leaves the previous index intact. A successful refresh replaces it. The scan does not download recordings or modify the relay's receipts. If a destination check fails, verify the login and folder before proceeding.

## Temporary playback storage

Use a dedicated, empty, local directory for `--cache`. The viewer account must own both this directory and the relay's `private` directory, with mode `0700`. Keep them outside SMB shares, snapshots, backups and recycle bins. A size-limited tmpfs can avoid persistent media files on the NAS. Allow for memory and swap use. The Pi inbox and the relay's temporary verification downloads have separate space requirements.

* The default budget is **2 GB** of plaintext playback files. A new request evicts the least recently used inactive files first. A single download runs at a time. Concurrent requests for the same recording reuse the same copy.
* A recording must fit in the budget and is downloaded in full before playback. The viewer checks its Proton file ID and plaintext size. When there is a matching relay receipt, it also checks the downloaded SHA-256 digest. Historical files without receipts only have identity and size checks.
* Active streams keep their files until the response ends. If other active streams leave too little space, retry after they finish. The web service checks for files idle for **15 minutes** once per minute. It clears abandoned playback copies on startup and refuses to open a playback directory already in use by another viewer on Linux.
* The budget covers successfully downloaded media plus the expected size of the current download. For a hard storage limit, also cap the cache volume itself. A stopped viewer cannot run its cleanup timer. Stop the viewer before inspecting unexpected files left by an interrupted CLI download.

Playback and the upload relay have separate responsibilities. Playback eviction only removes the disposable NAS copy. Remote retention, if enabled, is handled by the [relay](README.md).
