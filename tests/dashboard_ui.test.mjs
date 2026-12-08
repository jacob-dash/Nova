import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class Element {
 constructor(tag){this.tagName=tag;this.children=[];this.textContent='';this.attrs={};this.hidden=false;this.clientWidth=900;this.clientHeight=300;this.style={setProperty(){}};const own=new Set();this.classList={toggle:(c,on)=>on?own.add(c):own.delete(c),contains:c=>own.has(c),add:c=>own.add(c),remove:c=>own.delete(c)};}
 append(...nodes){this.children.push(...nodes);}
 replaceChildren(...nodes){this.children=nodes;}
 setAttribute(k,v){this.attrs[k]=v;} addEventListener(){}
}
const ids=['newsmap','marketwall','nova','streamwall','hytale'];
const T=1_000_000_200;
const data={time:T,interval:5,bucket_seconds:300,window_seconds:86400,
 apps:ids.map((id,i)=>({id,name:id,status:i===1?'down':'up',latency_ms:i===1?null:12,metrics:id==='newsmap'?{events_24h:40,queued:3}:id==='nova'?{calls_today:10,tokens_today:1300,uptime_seconds:4000}:id==='streamwall'?{filled:1,capacity:2,live:1,topics:3}:id==='hytale'?{mode:'headless',tps:19.84,online:7,connected_seconds:4000}:{},data:id==='newsmap'?{triage:'<b>claude</b>'}:{}})),
 series:{nova:[[T-T%300-300,60,0,0,4.5,9],[T-T%300,20,0,0,5,6]],marketwall:[[T-T%300,0,0,20,null,null]]}};
const text=n=>[n.textContent,...n.children.map(text)].join(' ');

test('monitor shows five tiles, 24h health and response chart, live with no controls',async()=>{
 const elements=new Map(),requests=[];let fail=false;
 const classes=new Set();
 const document={title:'',documentElement:{classList:{toggle:(c,on)=>on?classes.add(c):classes.delete(c),contains:c=>classes.has(c)}},addEventListener(){},getElementById(id){if(!elements.has(id))elements.set(id,new Element('div'));return elements.get(id);},createElement:t=>new Element(t),createElementNS:(_,t)=>new Element(t)};
 const context=vm.createContext({document,window:{addEventListener(){},innerWidth:1920,innerHeight:1080},AbortSignal,Date,setInterval(){},setTimeout(){},clearTimeout(){},
  fetch:async(path,options)=>{requests.push({path,options});if(fail)throw Error('offline');return{ok:true,json:async()=>structuredClone(data)};}});
 vm.runInContext(fs.readFileSync(new URL('../web/dashboard.js',import.meta.url),'utf8'),context);
 await new Promise(r=>setImmediate(r));
 const tiles=elements.get('app-cards').children;
 assert.equal(tiles.length,5);
 assert.match(text(tiles[2]),/100%/);
 assert.match(text(tiles[1]),/Down/);
 assert.match(text(tiles[4]),/19\.8\s*TPS.*7.*1h 6m/);
 assert.match(text(tiles[0]),/<b>claude<\/b>/); // untrusted text stays text
 const health=elements.get('health-chart').children;
 assert.equal(health.filter(n=>n.tagName==='svg').length,5);
 assert.equal(health.find(n=>n.tagName==='svg').children.length,288);
 assert.equal(elements.get('latency-chart').children[0].tagName,'svg');
 assert.equal(document.title,'1 down'); // the tab names what is wrong first
 fail=true;await vm.runInContext('refresh()',context);
 assert.equal(elements.get('app-cards').children.every(t=>/Unknown/.test(text(t))),true);
 assert.equal(document.title,'Connection lost');
 assert.equal(requests.every(r=>r.path==='/api/dashboard'&&!r.options.method),true);
 const html=fs.readFileSync(new URL('../web/dashboard.html',import.meta.url),'utf8');
 assert.equal(/<form|<select|<button|refresh/i.test(html),false);
});

test('operations shortcuts still expose Nova tools outside the dashboard',()=>{
 const source=fs.readFileSync(new URL('../discord/bridge.mjs',import.meta.url),'utf8');
 const context=vm.createContext({});vm.runInContext(source.slice(source.indexOf('const COMMANDS ='),source.indexOf('let sherlockRunning ='))+'\nglobalThis.helpers={lookupWords,privateLookup,helpText};',context);
 for(const name of ['ops','privateurl','expandproxy','dnssec','dorks','discordsearch','discordarchive','risks','kev','signals','canaries','workbench'])assert.equal(context.helpers.privateLookup(name,''),true);
 const raw='risk_register {"action":"finding","title":"A title with spaces"}';assert.deepEqual(Array.from(context.helpers.lookupWords('ops',raw)),[raw]);
});
