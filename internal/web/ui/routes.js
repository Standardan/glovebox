'use strict';

window.GloveboxRoutes = (() => {
  const streetsKey = 'glovebox-route-streets-v1';
  const snapKey = 'glovebox-route-snap-v1';
  let snapChoice = null;
  function rememberSnap(on) {
    snapChoice = on ? 'on' : 'off';
    try { localStorage.setItem(snapKey, snapChoice); } catch { /* Session only. */ }
  }
  // Store only this site's preference. No location or route is saved here.
  let choice = null;
  function storedStreetsChoice() {
    try { choice = localStorage.getItem(streetsKey); } catch { /* Session only. */ }
    return choice;
  }

  function chooseStreets(enable) {
    const allowed = enable && window.confirm(
      'Show streets and labels by default on this site? OpenStreetMap will see your IP address, site origin and the areas you view. This needs internet access. Turn Streets off to stop requests and clear permission.');
    choice = allowed ? 'on' : 'off';
    try { localStorage.setItem(streetsKey, choice); } catch { /* Session only. */ }
    return allowed;
  }

  // Normalized Web Mercator coordinates. Keep tracks crossing the date
  // line together by choosing the world copy nearest the previous fix.
  function appendClip(track, samples, start, next = Infinity) {
    const points = [];
    for (const [time, latitude, longitude] of samples) {
      if (start + time >= next) break;
      const prev = track.at(-1);
      const lat = Math.max(-85.051129, Math.min(85.051129, latitude)) * Math.PI / 180;
      let x = (longitude + 180) / 360;
      if (prev) x += Math.round(prev.x - x);
      const y = (1 - Math.asinh(Math.tan(lat)) / Math.PI) / 2;
      const seconds = start + time;
      const gap = !prev || seconds - prev.seconds > 1.5;
      const point = { x, y, time, seconds, gap };
      track.push(point);
      points.push(point);
    }
    return points;
  }

  // Snap to a real timestamp on the nearest segment of each pass. Gaps
  // are never selectable, and zooming in narrows the selection radius.
  function visitsNear(track, x, y, radius, position) {
    const visits = [];
    let best, prev;
    for (const p of track) {
      const a = p.gap ? p : prev;
      const dx = p.x - a.x, dy = p.y - a.y;
      const fraction = ((x - a.x) * dx + (y - a.y) * dy) / (dx * dx + dy * dy || 1);
      const t = Math.min(1, Math.max(0, fraction));
      const distance = Math.hypot(x - a.x - t * dx, y - a.y - t * dy);
      // Leaving the circle ends this pass, even when the very next
      // segment brings us straight back to the same crossing.
      if (p.gap || Math.hypot(x - a.x, y - a.y) > radius) best = null;
      if (distance <= radius) {
        const seconds = t < 0.5 ? a.seconds : p.seconds;
        if (!best) {
          best = { distance, seconds };
          visits.push(best);
        } else if (distance < best.distance ||
          (distance === best.distance && Math.abs(seconds - position) < Math.abs(best.seconds - position))) {
          best.distance = distance;
          best.seconds = seconds;
        }
      }
      prev = p;
    }
    return visits.sort((a, b) => a.distance - b.distance || Math.abs(position - a.seconds) - Math.abs(position - b.seconds));
  }

  function mount(view, player, telemetryURL, archiveOnly = false) {
    const get = id => view.querySelector('#route-' + id);
    const toggle = view.querySelector('#viewer-route');
    const panel = get('panel'), canvas = get('track'), marker = get('marker');
    const visits = get('visits'), streets = get('streets'), status = get('status');
    const snap = get('snap');
    const track = [], byClip = [];
    let controller, failures = 0, autoFit = true, online = false, drag;
    let width, height, cx, cy, zoom, scale, left, top, lastMarker, tileView;
    let matching, snapMessage = '', snapped = false, scanned = false;
    const hint = () => {
      if (byClip.length < player.clips.length) return 'Reading GPS · ' + byClip.length + ' / ' + player.clips.length;
      if (failures) return 'GPS unavailable in some clips. Reopen to retry.';
      if (snapMessage) return snapMessage;
      return track.length ? 'Tap the route to seek · Drag to pan' : 'No GPS recorded for this footage';
    };

    function redraw() {
      lastMarker = undefined;
      if (drag) drag.needsDraw = true;
      else draw();
    }

    function rawGPS() {
      matching?.abort();
      matching = null;
      snapped = false;
      snapMessage = '';
      get('source').hidden = true;
      snap.setAttribute('aria-pressed', 'false');
      snap.title = 'Match GPS to roads using OpenFreeMap';
      for (const p of track) {
        if (p.raw) {
          [p.x, p.y] = p.raw;
          delete p.raw;
        }
      }
      visits.hidden = true;
    }

    async function matchRoads() {
      if (!scanned || !online || !window.GloveboxRoads || track.length < 2 || matching || snapped) return;
      try { snapChoice = localStorage.getItem(snapKey); } catch { /* Session only. */ }
      if (snapChoice == null) {
        rememberSnap(window.confirm('Snap future routes to roads on this site? Your browser will request road tiles from OpenFreeMap covering your drive. This reveals your IP and approximate route. Exact GPS points and timestamps stay in the viewer. Turn Snap off to see original GPS.'));
      }
      if (snapChoice !== 'on') return;
      const task = matching = new AbortController();
      snap.setAttribute('aria-pressed', 'true');
      snap.title = 'Show original GPS and stop road matching';
      status.textContent = 'Matching roads…';
      try {
        const result = await window.GloveboxRoads.match(track, task.signal, (n,total) => {
          if (!task.signal.aborted) status.textContent = 'Matching roads · ' + n + ' / ' + total;
        });
        if (task.signal.aborted) return;
        let count = 0;
        for (const [i, point] of result.points.entries()) {
          if (!point) continue;
          // The marker, tap handler and line all share these points. Keep
          // their clip offsets, gap flags and original GPS coordinates.
          const p = track[i];
          p.raw = [p.x, p.y];
          p.x = point.x;
          p.y = point.y;
          count++;
        }
        get('source').hidden = !count;
        snapMessage = count ? count + ' of ' + track.length + ' points matched · Tap to seek'
          : result.partial ? 'Road data unavailable · Showing GPS' : 'No close road match · Showing GPS';
      } catch {
        if (task.signal.aborted) return;
        snapMessage = 'Road data unavailable · Showing GPS';
      }
      matching = null;
      snapped = true;
      visits.hidden = true;
      status.textContent = hint();
      redraw();
    }

    snap.onclick = () => {
      if (matching || snapped) {
        rememberSnap(false);
        rawGPS();
        redraw();
        status.textContent = 'Original GPS · Tap to seek';
      } else {
        snapChoice = null;
        try { localStorage.removeItem(snapKey); } catch { /* Session only. */ }
        matchRoads();
      }
    };

    // Scan only on demand, one file at a time, using the player's camera
    // preference and trying other available cameras if GPS is missing.
    async function readClip(clip, signal) {
      let failed = false;
      const cameras = [...new Set(['front', ...Object.keys(clip.cameras)])].filter(c => clip.cameras[c]);
      for (const camera of archiveOnly ? cameras.slice(0, 1) : cameras) {
        const file = clip.cameras[camera];
        if (!file) continue;
        try {
          const response = await fetch(telemetryURL(file) + '?route=1', { signal });
          if (!response.ok) { failed = true; continue; }
          const points = await response.json();
          if (points.length) return points;
        } catch {
          if (signal.aborted) return [];
          failed = true;
        }
      }
      if (failed && !signal.aborted) failures++;
      return [];
    }

    async function scan(signal) {
      scanned = false;
      status.textContent = hint();
      draw();
      while (byClip.length < player.clips.length) {
        const i = byClip.length;
        const samples = await readClip(player.clips[i], signal);
        if (signal.aborted) return;
        byClip.push(appendClip(track, samples, player.offsets[i], player.offsets[i + 1]));
        status.textContent = hint();
        if (i < 2 || i % 5 === 0 || byClip.length === player.clips.length) {
          if (drag) drag.needsDraw = true;
          else draw();
        }
      }
      scanned = true;
      draw();
      matchRoads();
    }

    function fit() {
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      for (const p of track) {
        minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
        minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
      }
      cx = (minX + maxX) / 2;
      cy = (minY + maxY) / 2;
      const size = Math.min(Math.max(1, width - 64) / (maxX - minX), Math.max(1, height - 64) / (maxY - minY));
      zoom = Math.max(1, Math.min(17, Math.floor(Math.log2(size / 256))));
    }

    // Images use the browser's normal HTTP cache. Redrawing the route as
    // more GPS arrives must not trigger more requests for the same view.
    function drawTiles() {
      if (!online) return;
      const next = [left, top, width, height, zoom].join('/');
      if (tileView === next) return;
      tileView = next;
      const tiles = get('tiles');
      tiles.replaceChildren();
      const n = 2 ** zoom;
      for (let x = Math.floor(left / 256); x * 256 < left + width; x++) {
        for (let y = Math.max(0, Math.floor(top / 256)); y < n && y * 256 < top + height; y++) {
          const img = new Image();
          img.alt = '';
          img.style.left = x * 256 - left + 'px';
          img.style.top = y * 256 - top + 'px';
          img.onerror = () => {
            if (!img.isConnected) return;
            img.remove();
            status.textContent = 'Street tiles unavailable · GPS still works';
          };
          img.src = 'https://tile.openstreetmap.org/' + zoom + '/' + ((x % n + n) % n) + '/' + y + '.png';
          tiles.append(img);
        }
      }
    }

    function draw() {
      if (panel.hidden || !canvas.clientWidth || !canvas.clientHeight) return;
      width = canvas.clientWidth;
      height = canvas.clientHeight;
      const density = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = width * density;
      canvas.height = height * density;
      get('fit').disabled = get('out').disabled = get('in').disabled = !track.length;
      streets.disabled = !online && !track.length;
      snap.disabled = !online || !scanned || track.length < 2 || !window.GloveboxRoads;
      get('credit').hidden = !online || !track.length;
      if (!track.length) return;
      // Show streets immediately around the first fixes, then fit the full
      // route once. Avoid loading many intermediate areas during long scans.
      if (autoFit && (!online || !tileView || byClip.length === player.clips.length)) fit();
      get('out').disabled = zoom <= 1;
      get('in').disabled = zoom >= 19;
      scale = 256 * 2 ** zoom;
      left = Math.round(cx * scale - width / 2);
      top = Math.round(cy * scale - height / 2);
      drawTiles();
      const ctx = canvas.getContext('2d');
      ctx.scale(density, density);
      ctx.lineJoin = ctx.lineCap = 'round';
      ctx.beginPath();
      for (const p of track) {
        const x = p.x * scale - left, y = p.y * scale - top;
        if (p.gap) ctx.moveTo(x, y);
        ctx.lineTo(x, y);
      }
      ctx.strokeStyle = '#10203f';
      ctx.lineWidth = 8;
      ctx.stroke();
      ctx.strokeStyle = '#53cbff';
      ctx.lineWidth = 4;
      ctx.stroke();
      lastMarker = undefined;
      update(player.i, player.master?.currentTime || 0);
    }

    function update(index, time) {
      if (panel.hidden) return;
      const p = window.GloveboxTelemetry.at(byClip[index] || [], time);
      if (p === lastMarker) return;
      lastMarker = p;
      marker.hidden = !p;
      if (p) marker.style.transform = 'translate(' + (p.x * scale - left) + 'px,' + (p.y * scale - top) + 'px)';
    }

    function choose(x, y) {
      if (!track.length) return;
      const matches = visitsNear(track, (x + left) / scale, (y + top) / scale, 22 / scale, player.position());
      visits.hidden = matches.length < 2;
      if (!matches.length) {
        status.textContent = 'Tap closer to the blue line';
        return;
      }
      const options = matches.map(({ seconds }) => new Option(fmtClock(new Date(player.firstMs + seconds * 1000)), String(seconds)));
      visits.replaceChildren(...options);
      status.textContent = matches.length > 1 ? 'Nearby passes' : 'Selected · ' + options[0].text;
      player.seek(matches[0].seconds);
    }

    visits.onchange = () => player.seek(Number(visits.value));
    canvas.onpointerdown = e => {
      if (!e.isPrimary || e.button !== 0 || !track.length) return;
      canvas.setPointerCapture(e.pointerId);
      drag = { id: e.pointerId, x: e.clientX, y: e.clientY };
    };
    canvas.onpointermove = e => {
      if (drag?.id !== e.pointerId) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.hypot(dx, dy) > 5) drag.moved = true;
      if (drag.moved) get('layer').style.transform = 'translate(' + dx + 'px,' + dy + 'px)';
    };
    canvas.onpointerup = e => {
      if (drag?.id !== e.pointerId) return;
      if (drag.moved) {
        autoFit = false;
        cx -= (e.clientX - drag.x) / scale;
        cy -= (e.clientY - drag.y) / scale;
        drag.needsDraw = true;
      } else {
        const rect = canvas.getBoundingClientRect();
        choose(e.clientX - rect.left, e.clientY - rect.top);
      }
    };
    canvas.onlostpointercapture = e => {
      if (drag?.id !== e.pointerId) return;
      if (drag.needsDraw) draw();
      drag = null;
      get('layer').style.transform = '';
    };
    canvas.onkeydown = e => {
      if (!track.length) return;
      if (e.key === 'Enter') choose(width / 2, height / 2);
      else {
        const move = { ArrowLeft: [-1,0], ArrowRight: [1,0], ArrowUp: [0,-1], ArrowDown: [0,1] }[e.key];
        if (!move) return;
        autoFit = false;
        cx += move[0] * (e.shiftKey ? 8 : 48) / scale;
        cy += move[1] * (e.shiftKey ? 8 : 48) / scale;
        draw();
      }
      e.preventDefault();
      e.stopPropagation();
    };
    get('in').onclick = () => { autoFit = false; zoom++; draw(); };
    get('out').onclick = () => { autoFit = false; zoom--; draw(); };
    get('fit').onclick = () => { autoFit = true; fit(); draw(); };
    function setStreets(on) {
      online = on;
      streets.setAttribute('aria-pressed', String(on));
      streets.title = on ? 'Turn off street tiles and clear permission' : 'Load street names from OpenStreetMap';
      get('credit').hidden = !on || !track.length;
      if (!on) {
        rawGPS();
        tileView = null;
        get('tiles').replaceChildren();
      }
    }
    streets.onclick = () => {
      setStreets(chooseStreets(!online));
      status.textContent = hint();
      draw();
      if (online) matchRoads();
    };

    const observer = new ResizeObserver(draw);
    function destroy() {
      observer.disconnect();
      controller?.abort();
      drag = null;
      get('layer').style.transform = '';
      setStreets(false);
      visits.hidden = true;
      marker.hidden = true;
    }
    toggle.onclick = () => {
      if (archiveOnly && panel.hidden && (byClip.length < player.clips.length || failures) &&
        !window.confirm('Read GPS from Proton Drive? The server may need to download one video per minute of this recording (' +
          player.clips.length + ' clips). Close the map to stop the scan.')) return;
      panel.hidden = !panel.hidden;
      view.classList.toggle('route-open', !panel.hidden);
      toggle.setAttribute('aria-expanded', String(!panel.hidden));
      player.bumpChrome();
      if (panel.hidden) return destroy();
      const saved = storedStreetsChoice();
      setStreets(saved === 'on' || (saved !== 'off' && chooseStreets(true)));
      if (failures) {
        byClip.length = track.length = failures = 0;
        autoFit = true;
      }
      controller = new AbortController();
      observer.observe(canvas);
      scan(controller.signal);
    };
    return { update, destroy };
  }

  return { mount, appendClip, visitsNear };
})();
