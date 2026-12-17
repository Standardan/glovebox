import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';

function harness(globals = {}) {
  const context = vm.createContext({ window: {}, ...globals });
  for (const name of ['telemetry', 'routes']) {
    vm.runInContext(readFileSync(new URL('../internal/web/ui/' + name + '.js', import.meta.url), 'utf8'), context);
  }
  return context.window.GloveboxRoutes;
}
const { appendClip, visitsNear } = harness();

test('Taps seek in the viewer timeline, including short clips and overlapping tails', () => {
  const route = [];
  appendClip(route, [[0, 1, 2], [1, 1, 3], [2, 1, 4]], 0, 2);
  const second = appendClip(route, [[0.25, 1, 5], [1, 1, 6]], 2);
  assert.equal(route.length, 4);
  assert.equal(second[0].gap, false);
  assert.equal(second[0].time, 0.25);
  assert.equal(visitsNear(route, second[0].x, second[0].y, 0.001, 0)[0].seconds, 2.25);
});

test('Do not draw or seek across missing footage and GPS outages', () => {
  const route = [];
  appendClip(route, [[0, 1, 1], [1, 1, 2], [9, 1, 3]], 0);
  appendClip(route, [], 10);
  appendClip(route, [[0, 1, 4]], 90);
  const gaps = [2, 3];
  for (const i of gaps) {
    assert.equal(route[i].gap, true);
    assert.equal(visitsNear(route, (route[i-1].x + route[i].x) / 2, route[i].y, 0.0001, 0).length, 0);
  }
  assert.equal(visitsNear(route, route[3].x, route[3].y, 0.0001, 0)[0].seconds, 90);
});

test('Repeated passes are selectable with the closest time preferred for a tie', () => {
  const route = [];
  appendClip(route, [[0, 1, 1], [1, 1, 2], [2, 1, 3], [3, 1, 2], [4, 1, 1]], 0);
  const matches = visitsNear(route, route[1].x, route[1].y, 0.0001, 4);
  assert.deepEqual(Array.from(matches, p => p.seconds), [3, 1]);
});

test('Date line crossing stays local and near-pole projection is finite', () => {
  const route = [];
  appendClip(route, [[0, 90, 179.99], [1, 90, -179.99]], 0);
  assert.ok(Number.isFinite(route[0].y));
  assert.ok(Math.abs(route[0].x - route[1].x) < 0.001);
});

test('The panel loads on demand, seeks the selected clip, and requires separate consent for tiles', async () => {
  const requests = [], tiles = [], seeks = [], nodes = {};
  const view = {
    classList: { toggle() {} },
    querySelector: id => nodes[id] ??= {
      hidden: true, style: {}, clientWidth: 300, clientHeight: 200,
      setAttribute() {}, replaceChildren() {}, append() {},
      getContext: () => ({ scale() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {} })
    }
  };
  const player = {
    clips: [{ cameras: { front: 'a', back: 'b' } }, { cameras: { front: 'c' } }],
    offsets: [0, 30], firstMs: 0, i: 0,
    bumpChrome() {}, position: () => 0, seek: seconds => seeks.push(seconds)
  };
  let consent = false, prompts = 0;
  const storage = new Map();
  const app = harness({
    window: { confirm() { prompts++; return consent; } },
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    AbortController,
    ResizeObserver: class { observe() {} disconnect() {} },
    Image: class { style = {}; set src(url) { tiles.push(url); } },
    Option: class {}, fmtClock: String,
    fetch: async url => {
      requests.push(url);
      return { ok: true, json: async () => url.startsWith('c') ? [[0.5, 1, 2]] : [] };
    }
  });
  const map = app.mount(view, player, file => file);
  assert.equal(requests.length, 0);
  nodes['#viewer-route'].onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(requests, ['a?route=1', 'b?route=1', 'c?route=1']);
  map.update(1, 0.5);
  assert.equal(nodes['#route-marker'].hidden, false);
  map.update(1, 1.6);
  assert.equal(nodes['#route-marker'].hidden, true);
  nodes['#route-track'].onkeydown({ key: 'Enter', preventDefault() {}, stopPropagation() {} });
  assert.deepEqual(seeks, [30.5]);
  assert.equal(tiles.length, 0);
  assert.equal(prompts, 1, 'first open asks before any tile request');
  nodes['#route-streets'].onclick();
  assert.equal(tiles.length, 0);
  consent = true;
  nodes['#route-streets'].onclick();
  assert.ok(tiles.length > 0);
  assert.ok(tiles.every(url => url.startsWith('https://tile.openstreetmap.org/')));
  assert.equal(nodes['#route-credit'].hidden, false);
  assert.equal(storage.get('glovebox-route-streets-v1'), 'on');
  const count = tiles.length;
  nodes['#viewer-route'].onclick();
  assert.equal(nodes['#route-panel'].hidden, true);
  const before = prompts;
  nodes['#viewer-route'].onclick();
  assert.ok(tiles.length > count, 'streets are enabled automatically after consent');
  assert.equal(prompts, before);
  nodes['#route-streets'].onclick();
  assert.equal(nodes['#route-credit'].hidden, true);
  assert.equal(storage.get('glovebox-route-streets-v1'), 'off');
  const after = tiles.length;
  nodes['#viewer-route'].onclick();
  nodes['#viewer-route'].onclick();
  assert.equal(tiles.length, after, 'turning Streets off revokes consent');
  assert.equal(prompts, before, 'the declined choice is remembered too');
});

test('Archive route requests wait for download permission and use one camera per minute', async () => {
  const nodes = {}, requests = [], prompts = [];
  const view = {
    classList: { toggle() {} },
    querySelector: id => nodes[id] ??= {
      hidden: true, style: {}, clientWidth: 200, clientHeight: 200,
      setAttribute() {}, replaceChildren() {},
    },
  };
  const player = {
    clips: [{ cameras: { back: 'back', front: 'front' } }, { cameras: { left: 'left', back: 'rear' } }],
    offsets: [0, 60], bumpChrome() {},
  };
  const app = harness({
    window: { confirm(message) { prompts.push(message); return prompts.length === 2; } },
    AbortController,
    ResizeObserver: class { observe() {} disconnect() {} },
    fetch: async url => { requests.push(url); return { ok: true, json: async () => [] }; },
  });
  app.mount(view, player, file => file, true);
  nodes['#viewer-route'].onclick();
  assert.equal(requests.length, 0);
  assert.equal(nodes['#route-panel'].hidden, true);
  nodes['#viewer-route'].onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(prompts[0], /Proton Drive/);
  assert.match(prompts[2], /OpenStreetMap/);
  assert.deepEqual(requests, ['front?route=1', 'left?route=1']);
  assert.equal(nodes['#route-streets'].disabled, true);
  assert.match(nodes['#route-status'].textContent, /No GPS/);
});
