# Find footage along a drive

1. Open a drive under **Recent** on the Pi or **Drives** on the archive server. You can also open a playable **Saved** or **Sentry** event.
2. Select the pin at the top of the [viewer](viewer.md), or press **M**. The viewer reads GPS data one clip at a time. You can watch the route appear while it scans.
3. Accept the first **Streets** prompt to see the route over OpenStreetMap streets. Drag to pan, use **+** and **−** to zoom in for street names, and choose **Fit** to see the whole drive.
4. Accept the separate **Snap** prompt once to automatically line up routes with roads. Tap **✓ Snap** to see the original GPS and turn automatic matching off. Tap **Snap** again to enable it. This requires Streets and at least two GPS samples.
5. Tap the blue line where you want to see the footage. All active cameras jump to the closest recorded position and keep their play or pause state. If you passed the same spot more than once, use **Nearby passes** to choose another timestamp. Zoom in to separate close streets.
6. Select the pin again to close the map. On narrow phones this also restores the camera selector and telemetry overlay.

With keyboard focus on the map, pan with the arrow keys. Hold Shift for smaller moves. Press Enter to select the position at the crosshair.

## Viewing a Proton Drive archive

Open the read-only archive server's **Library** to see drives, Sentry events and saved clips together. Select a date to narrow the list, or choose a category in the navigation bar. Browsing the listing does not fetch the camera videos. Opening a recording can download video from Proton Drive to the server's temporary playback cache. Use the camera selector for a particular angle or **Grid** for synchronized views.

The server asks before scanning an archived route. It may need to download one camera file per minute of the recording, even if you only play a few seconds. Close the panel to stop requesting additional clips. The player and route reader prefer the front camera for archived telemetry and use another camera only when that file is absent. A missing or unreadable GPS track on the chosen camera can leave a gap. Reading archive footage needs a server connection to Proton Drive. Loading street names is a separate choice.

Car-encrypted recordings have a lock icon. Open the recording and select individual camera files to download, then open them in [Tesla’s viewer](https://dashcam.tesla.com). Glovebox cannot extract the route or play encrypted footage.

## Privacy and connectivity

The blue line and playback marker work over local Wi-Fi, including a Pi hotspot without internet. The viewer reads locations embedded in the original recordings. It does not ask for the phone's location. Protect the Pi's network because anyone with access to the recording API can also read this information.

**Streets** asks for permission on the first visit to the map. The viewer remembers your answer on this browser for this site when local storage is available. The Pi and the archive server have separate permissions. Accepting enables street tiles automatically when you open a route. To revoke permission, tap **✓ Streets**. This removes the visible tiles and stops new requests. Tap **Streets** again to reconsider.

With permission, your browser requests the visible map tiles directly from OpenStreetMap. This reveals your IP address, the site's origin and the area in view, potentially including your home or workplace. It may use cellular data if the phone has a separate internet connection. The viewer sends no video, timestamps or GPS sample list to the map provider. Normal browser caching applies. See the [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) and [OpenStreetMap attribution](https://www.openstreetmap.org/copyright).

With Snap enabled, the browser also requests zoom 14 vector tiles along the **whole route** from [OpenFreeMap](https://openfreemap.org/), including areas outside the screen. These requests reveal your IP and approximate route to the provider. Matching uses the [OpenMapTiles transportation layer](https://openmaptiles.org/schema/#transportation) locally. The requests contain tile numbers without your precise GPS samples or timestamps. Turning off Streets stops both kinds of requests. The Snap preference is remembered independently. To clear automatic matching, turn off Snap first.

If road data fails to load, the viewer keeps the recorded positions for those areas. The Pi and archive server each show the selected recording from their own library.

## Accuracy and missing locations

Snap estimates the road using distance, travel direction, one-way tags and continuity across adjacent samples. It leaves points without a plausible match within 32 meters at their original locations. It does not fill gaps, change recording timestamps or rewrite any footage. Stationary samples may remain off the road. Nearby parallel roads, parking lots, steep turns, bridges and outdated map data can give incorrect results. Use the original GPS and camera footage to verify a location.

The viewer requests the same protected clip path as the HUD, adding `?route=1` to `/api/telemetry/{snapshot}/{path...}`. The result contains arrays of media seconds, latitude and longitude at most twice per second. The browser adds each clip's timeline offset, including short clips. It seeks to a recorded sample and draws no connecting line across gaps longer than 1.5 seconds. The playback dot disappears when its current sample is more than a second old.

GPS accuracy and video timing can vary. Footage without usable GPS, including some parked events, has no route. Encrypted recordings require the existing external viewer. An event's single estimated location cannot identify which street you were driving on at a given moment. A recording that disappears while scanning can leave a partial route. Close and reopen the panel to retry failed reads.

## Checks

Run `go test ./internal/web ./cmd/clip-telemetry` and `node --test scripts/roads.test.mjs scripts/routes.test.mjs scripts/archive-viewer.test.mjs`. For a Pi check, open a drive spanning two minutes while disconnected from the internet. Tap the second minute of the track and compare the viewer clock and camera views with the recorded telemetry. Confirm switching back to the first minute updates the marker. Verify in the browser network inspector that street requests require permission and that vector tiles additionally require Snap consent. Toggle Snap at a fixed zoom to compare coordinates and confirm the clock stays put.

## Updating the bundled vector reader

The browser loads the local `road-vector.js` bundle without a CDN. To reproduce it, use a clean directory, install the pinned modules, and bundle this entry point. Retain the dependency licenses at the top of the generated file when replacing it.

```sh
npm install @mapbox/vector-tile@2.0.5 @mapbox/point-geometry@1.1.0 pbf@4.0.2 esbuild@0.28.2
cat > decode.js <<'EOF'
import {VectorTile} from '@mapbox/vector-tile';
import Pbf from 'pbf';
export function roads(bytes) {
  return new VectorTile(new Pbf(new Uint8Array(bytes))).layers.transportation;
}
EOF
npx esbuild decode.js --bundle --format=iife --global-name=RoadTile --target=es2020 --outfile=road-vector.js
```
