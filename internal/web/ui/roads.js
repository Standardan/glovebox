'use strict';

// Match locally. Only integer tile numbers ever leave this browser.
window.GloveboxRoads = (() => {
  const N = 2 ** 14, cell = 1 / 64, radius = 32;
  const driveable = new Set(['motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'minor', 'service', 'track']);
  const source = 'https://tiles.openfreemap.org/planet';

  // A tile has roughly 2 km sides in temperate areas. Spatial buckets limit
  // the work for dense cities. Coordinates remain unwrapped at the date line.
  function indexRoads(layer) {
    const index = new Map();
    if (!layer) return index;
    for (let i = 0; i < layer.length; i++) {
      const f = layer.feature(i), tags = f.properties;
      if (f.type !== 2 || !driveable.has(tags.class) || tags.indoor ||
          tags.access === 'no' || tags.subclass === 'pedestrian') continue;
      for (const line of f.loadGeometry()) {
        for (let j = 1; j < line.length; j++) {
          const a = line[j-1], b = line[j], k = f.extent;
          const x = a.x/k, y = a.y/k, dx = (b.x-a.x)/k, dy = (b.y-a.y)/k;
          const length = Math.hypot(dx, dy);
          if (!length) continue;
          const segment = { x, y, dx, dy, length, one: Number(tags.oneway) || 0 };
          const steps = Math.ceil(length / cell * 2);
          let last;
          for (let step = 0; step <= steps; step++) {
            const key = Math.floor((x + dx*step/steps)/cell) + ',' + Math.floor((y + dy*step/steps)/cell);
            if (key === last) continue;
            if (!index.has(key)) index.set(key, []);
            index.get(key).push(segment);
            last = key;
          }
        }
      }
    }
    return index;
  }

  function nearby(track, i, index) {
    const p = track[i], tx = Math.floor(p.x*N), ty = Math.floor(p.y*N);
    const x = p.x*N-tx, y = p.y*N-ty;
    const meters = 40075016.686 / (N * Math.cosh(Math.PI * (1 - 2*p.y)));
    // Estimate heading over several samples so stationary GPS noise doesn't
    // determine the street. Never use a fix on the other side of a gap.
    let before = i, after = i;
    while (before > 0 && i-before < 3 && !track[before].gap) before--;
    while (after+1 < track.length && after-i < 3 && !track[after+1].gap) after++;
    const hx = (track[after].x-track[before].x)*N, hy = (track[after].y-track[before].y)*N;
    const distance = Math.hypot(hx, hy);
    if (distance*meters < 5) return [];
    const reach = Math.ceil(radius / meters / cell + 0.5);
    const cx = Math.floor(x/cell), cy = Math.floor(y/cell), segments = new Set();
    for (let u = cx-reach; u <= cx+reach; u++) {
      for (let v = cy-reach; v <= cy+reach; v++) {
        for (const s of index.get(u+','+v) || []) segments.add(s);
      }
    }
    const candidates = [];
    for (const s of segments) {
      const dot = (hx*s.dx + hy*s.dy) / (distance*s.length);
      const alignment = s.one ? dot*Math.sign(s.one) : Math.abs(dot);
      if (alignment < 0.72) continue;
      const t = Math.min(1, Math.max(0, ((x-s.x)*s.dx + (y-s.y)*s.dy) / (s.length*s.length)));
      const sx = s.x + t*s.dx, sy = s.y + t*s.dy;
      const dx = (sx-x)*meters, dy = (sy-y)*meters;
      const score = Math.hypot(dx,dy) + 18*(1-alignment);
      if (score <= radius) candidates.push({ x: (tx+sx)/N, y: (ty+sy)/N, dx, dy, score });
    }
    return candidates.sort((a,b) => a.score-b.score).slice(0,6);
  }

  // Prefer a consistent offset along a run over jumping between parallel
  // streets. A null point means keep the actual GPS fix.
  function select(track, rows) {
    const result = Array(track.length).fill(null);
    let previous = [];
    for (let i = 0; i <= track.length; i++) {
      const current = rows[i] || [];
      if (previous.length && (!current.length || track[i].gap)) {
        let best = previous.reduce((a,b) => a.cost <= b.cost ? a : b);
        for (let j = i-1; best; j--, best = best.prev) result[j] = { x: best.x, y: best.y };
        previous = [];
      }
      for (const c of current) {
        c.cost = previous.length ? Infinity : c.score;
        for (const b of previous) {
          const cost = b.cost + c.score + 2*Math.hypot(c.dx-b.dx, c.dy-b.dy);
          if (cost < c.cost) { c.cost = cost; c.prev = b; }
        }
      }
      previous = current;
    }
    return result;
  }

  async function request(url, signal) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal.aborted) throw new Error('cancelled');
    signal.addEventListener('abort', abort, { once: true });
    const timeout = setTimeout(abort, 12000);
    try {
      const response = await fetch(url, {
        signal: controller.signal, credentials: 'omit', referrerPolicy: 'no-referrer', redirect: 'error'
      });
      if (!response.ok) throw new Error('road tile unavailable');
      return await response.arrayBuffer();
    } finally {
      clearTimeout(timeout);
      signal.removeEventListener('abort', abort);
    }
  }

  async function match(track, signal, progress) {
    const groups = new Map(), rows = [];
    for (let i = 0; i < track.length; i++) {
      const p = track[i];
      if (p.gap && (i+1 === track.length || track[i+1].gap)) continue;
      const key = ((Math.floor(p.x*N)%N + N)%N) + '/' + Math.floor(p.y*N);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(i);
    }
    if (!groups.size) return { points: [], partial: false };
    const meta = JSON.parse(new TextDecoder().decode(await request(source, signal)));
    const template = meta.tiles[0];
    if (!/^https:\/\/tiles\.openfreemap\.org\/planet\/[\w-]+\/\{z\}\/\{x\}\/\{y\}\.pbf$/.test(template)) {
      throw new Error('Unexpected road tile source');
    }
    const queue = groups.entries();
    let done = 0, failures = 0;
    async function worker() {
      while (!signal.aborted && failures < 3) {
        const next = queue.next();
        if (next.done) return;
        const [key, positions] = next.value;
        try {
          const bytes = await request(template.replace('{z}/{x}/{y}', '14/'+key), signal);
          if (signal.aborted) return;
          const roads = indexRoads(RoadTile.roads(bytes));
          for (const i of positions) rows[i] = nearby(track, i, roads);
        } catch {
          if (signal.aborted) return;
          failures++;
        }
        progress(++done, groups.size);
      }
    }
    await Promise.all([worker(), worker()]);
    return { points: signal.aborted ? [] : select(track, rows), partial: failures > 0 };
  }
  return { match, select, nearby, indexRoads };
})();
