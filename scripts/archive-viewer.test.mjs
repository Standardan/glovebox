import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';

const source = readFileSync(new URL('../internal/web/ui/app.js', import.meta.url), 'utf8');

async function library(hash, data = {}) {
  const requests = [], selectors = new Map(), tags = [];
  class Node {
    classList = { toggle() {}, contains() { return false; }, remove() {} };
    children = [];
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    setAttribute(name, value) { this[name] = value; }
    addEventListener() {}
    remove() { this.removed = true; }
  }
  const document = {
    documentElement: { hasAttribute: name => name === 'data-archive' }, body: new Node(),
    addEventListener() {}, querySelectorAll: () => [],
    querySelector(selector) {
      if (!selectors.has(selector)) selectors.set(selector, new Node());
      return selectors.get(selector);
    },
    createElement(tag) { tags.push(tag); return new Node(); },
    createElementNS: () => new Node(), createTextNode: text => text,
  };
  const fetch = async url => {
    requests.push(url);
    return { ok: true, json: async () => {
      if (data[url]) return data[url];
      if (url === '/api/recent') return [
        { start: '2026-12-15T15:02:00', cameras: { front: {} } },
        { start: '2026-12-15T15:01:00', cameras: { front: {}, back: {} } },
      ];
      if (url.endsWith('kind=sentry')) return [
        { id: 'event-2', time: '2026-12-16T04:10:00', kind: 'sentry', clips: 1, cameras: ['front'] },
      ];
      return [];
    }};
  };
  const window = { addEventListener() {}, scrollTo() {} };
  vm.runInNewContext(source, { document, location: { hash }, window, Node, fetch, clearTimeout });
  await new Promise(resolve => setImmediate(resolve));
  return { requests, selectors, tags, page: document.querySelector('#view').children };
}

test('An archive hash cannot activate Pi controls or start background device jobs', async () => {
  const { requests, selectors, tags } = await library('#/settings');
  assert.deepEqual(requests, ['/api/recent', '/api/events?kind=sentry', '/api/events?kind=saved']);
  assert.equal(selectors.get('#nav [data-nav=settings]').removed, true);
  assert.equal(selectors.get('#nav [data-nav=car]').removed, true);
  assert.equal(tags.includes('video'), false);
  assert.equal(tags.includes('img'), false);
});

test('The archive groups minutes into drives, sorts events before older drives, and filters by day', async () => {
  const { page: [tools, list] } = await library('#/');
  const links = () => list.children.map(row => row.href).filter(Boolean);
  assert.deepEqual(links(), ['#/event/sentry/event-2', '#/drive/2026-12-15T15%3A01%3A00']);
  const select = tools.children[1];
  select.value = '2026-12-15';
  select.onchange();
  assert.deepEqual(links(), ['#/drive/2026-12-15T15%3A01%3A00']);
});

test('Browsing Saved requests only the listing, including when empty', async () => {
  const { requests } = await library('#/saved');
  assert.deepEqual(requests, ['/api/events?kind=saved']);
});

test('Encrypted events offer camera downloads without video, ZIP or GPS requests', async () => {
  const path = '/api/events/saved/2026-12-16_04-10-00?encrypted=1';
  const { requests, tags, page } = await library('#/event/saved/2026-12-16_04-10-00/enc', {
    [path]: {
      encrypted: true, time: '2026-12-16T04:10:00',
      clips: [{ start: '2026-12-16T04:10:00', cameras: {
        front: { snapshot: 'archive', path: 'TeslaCam/EncryptedClips/SavedClips/front.mp4', size: 101 },
      } }],
    },
  });
  assert.deepEqual(requests, [path]);
  assert.equal(tags.includes('video'), false);
  assert.match(JSON.stringify(page), /front\.mp4\?layout=2&download=1/);
  assert.doesNotMatch(JSON.stringify(page), /\/zip/);
});
