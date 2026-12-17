import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

function harness(fetch) {
  const context = vm.createContext({ window: {}, fetch, AbortController, setTimeout, clearTimeout, TextDecoder });
  for (const file of ['road-vector','roads','routes']) {
    vm.runInContext(readFileSync(new URL('../internal/web/ui/'+file+'.js', import.meta.url), 'utf8'),context);
  }
  return context.window;
}

const {GloveboxRoads: roads, GloveboxRoutes: routes} = harness();
const n = 16384;
const pts = [0.42,0.44,0.46,0.48,0.50].map((x,i) =>
  ({ x:(n/2+x)/n, y:(n/2+0.504)/n, gap:i===0, seconds:i/2+60, time:i/2 }));
function road(y=500,properties={},type=2) {
  return { type, properties:{class:'minor',...properties}, extent:1000,
    loadGeometry:()=>[[{x:100,y},{x:900,y}]] };
}
function candidates(features, track=pts) {
  const index=roads.indexRoads({length:features.length,feature:i=>features[i]});
  return track.map((_,i)=>roads.nearby(track,i,index));
}
test('Offset track lands on road, avoids footpaths and opposing lanes, retains seek times',()=>{
  const choices = candidates([road(504,{class:'path'}),road(503,{oneway:-1}),road(),road(504,{},3)]);
  const fixed = roads.select(pts,choices);
  assert.equal(fixed.length,5);
  const track=pts.map((p,i)=>({...p,...fixed[i]}));
  for (const p of track) assert.equal(p.y,(n/2+0.5)/n);
  assert.notEqual(pts[2].y,track[2].y);
  assert.equal(routes.visitsNear(track,track[2].x,track[2].y,0.0000001,0)[0].seconds,61);
});
test('No movement, distant roads, missing tiles and gaps retain original GPS',()=>{
  const still=pts.map(p=>({...p,x:pts[0].x}));
  assert.ok(candidates([road()],still).every(row=>!row.length));
  assert.ok(candidates([road(540)]).every(row=>!row.length));
  const rows=candidates([road()]);
  rows[2]=[];
  const fixed=roads.select(pts,rows);
  assert.equal(fixed[2],null);
  assert.ok(fixed[3] && fixed[1]);
  assert.ok(candidates([road()],pts.map(p=>({...p,gap:true}))).every(row=>!row.length));
});
test('Parallel roads prefer consistent offsets and gaps reset continuity',()=>{
  const row=(dx,score)=>({x:dx,y:0,dx,dy:0,score});
  const corrected=roads.select([{gap:true},{},{},{gap:true}],[
    [row(5,5)],[row(-4,4),row(5,5)],[row(5,5)],[row(-4,4),row(5,5)]
  ]);
  assert.deepEqual(Array.from(corrected,p=>p.x),[5,5,5,-4]);
});
test('Only integer tile URLs are sent, with no referrer or credentials. Missing roads fall back.',async()=>{
  const calls=[];
  const service=harness(async (url,opts)=>{
    calls.push(url);
    assert.equal(opts.credentials,'omit');
    assert.equal(opts.referrerPolicy,'no-referrer');
    return {ok:calls.length===1,arrayBuffer:async()=>new TextEncoder().encode(
      JSON.stringify({tiles:['https://tiles.openfreemap.org/planet/test/{z}/{x}/{y}.pbf']}))};
  });
  const result=await service.GloveboxRoads.match(pts,new AbortController().signal,()=>{});
  assert.deepEqual(calls,['https://tiles.openfreemap.org/planet','https://tiles.openfreemap.org/planet/test/14/8192/8192.pbf']);
  assert.equal(result.partial,true);
  assert.ok(result.points.every(p=>p===null));
});
test('Untrusted tile templates are rejected before fetching tiles',async()=>{
  const app=harness(async()=>({ok:true,arrayBuffer:async()=>new TextEncoder().encode(
    JSON.stringify({tiles:['https://untrusted.example/{z}/{x}/{y}']}))}));
  await assert.rejects(app.GloveboxRoads.match(pts,new AbortController().signal,()=>{}),/Unexpected road/);
});
