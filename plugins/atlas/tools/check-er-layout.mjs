import {readConfig} from './config.mjs';
const config=readConfig();
// Read-only real-data quality audit. The baseline geometry is the former
// Dagre/independent-router capture; no source graph or browser state is changed.
import fs from 'node:fs/promises';
import {createServer} from 'vite';
const base=process.argv.slice(2).find(value=>!value.startsWith('--'))??config.hostOrigin;
const [snapshot,uml,er]=await Promise.all(['snapshot','uml','er'].map(async name=>{const response=await fetch(base+'/api/'+name);if(!response.ok)throw new Error(name+': '+response.status);return response.json();}));
if(er.sourceRevision!==snapshot.revision||uml.sourceRevision!==snapshot.revision)throw new Error('Mixed source revisions');
const server=await createServer({optimizeDeps:{noDiscovery:true},server:{middlewareMode:true}});
try{
  const {buildAtlas}=await server.ssrLoadModule('/src/atlas/model.ts'),{routeQuality}=await server.ssrLoadModule('/src/layout/route-quality.ts');
  const start=performance.now(),atlas=buildAtlas({jobId:0,aspects:snapshot.aspects,elements:uml.elements,er,viewport:{width:1500,height:900}}),durationMs=performance.now()-start;
  const previous=JSON.parse(await fs.readFile(new URL('../fixtures/er-layout-before.json',import.meta.url),'utf8'));
  const byId=new Map(snapshot.elements.map(e=>[e.id,e])),unassociated=er.entities.filter(e=>atlas.erAssociationCounts[e.id]===0).map(e=>{
    const ids=new Set([e.id,...e.fields.map(f=>f.id)]),traces=snapshot.relationships.filter(r=>(ids.has(r.source)||ids.has(r.target))&&byId.get(r.source)?.aspect!==byId.get(r.target)?.aspect);
    return {id:e.id,fields:e.fields.length,crossAspectRecords:traces.length};
  });
  const report={sourceRevision:snapshot.revision,elements:snapshot.elements.length,relationshipRecords:snapshot.relationships.length,entities:er.entities.length,dataRecords:er.relationships.length,missingRouteRecords:er.relationships.filter(r=>!atlas.erRoutes[r.sourceRecordId]).map(r=>r.sourceRecordId),routeFailures:atlas.erRouteFailures,durationMs,coordinateUnits:'Atlas world units; crossing counts include T junctions; aliases count once',baselineRevision:previous.sourceRevision,baseline:routeQuality(previous.erRoutes),current:atlas.erRouteQuality,unassociated};
  console.log(JSON.stringify(report,null,2));
  if(process.argv.includes('--write'))await fs.writeFile(new URL('../docs/er-layout-benchmark.json',import.meta.url),JSON.stringify(report,null,2)+'\n');
  if(report.missingRouteRecords.length||report.routeFailures)process.exitCode=1;
}finally{await server.close();}
