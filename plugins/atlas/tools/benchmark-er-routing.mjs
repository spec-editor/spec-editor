// Synthetic workload, deliberately separate from the real source audit.
import {createServer} from 'vite';
const server=await createServer({optimizeDeps:{noDiscovery:true},server:{middlewareMode:true}});
try{
  const {buildAtlas}=await server.ssrLoadModule('/src/atlas/model.ts');
  const entities=Array.from({length:20},(_,i)=>({id:'N'+i,name:'Node '+i,status:'confirmed',tableName:null,fields:[]}));
  const relation=(source,target,i)=>({sourceRecordId:'r'+i,source,target,sourceEndpointId:source,targetEndpointId:target,relationshipType:'references',role:'relates',kind:'association',sourceMultiplicity:null,targetMultiplicity:null,sourceRole:null,targetRole:null,sourceNavigable:null,targetNavigable:null,methodologyCardinality:null});
  const relationships=entities.flatMap((e,i)=>[relation(e.id,entities[(i+1)%20].id,i),...(i%2===0?[relation(e.id,entities[(i+5)%20].id,i+20)]:[])]);
  const er={profileId:'synthetic',sourceRevision:'synthetic',entities,relationships,omittedRecords:[],diagnostics:[]};
  const start=performance.now(),atlas=buildAtlas({jobId:0,aspects:[{id:'data_entities',title:'Data Entities',elementCount:20,elementTypes:['entity'],defaultDiagram:'er',kernelAdded:false}],elements:entities.map(e=>({id:e.id,name:e.name,aspect:'data_entities',kind:'class',stereotype:null,parent:null,properties:[],operations:[],codeLocations:[]})),er,viewport:{width:1500,height:900}});
  console.log(JSON.stringify({synthetic:true,entities:20,records:30,durationMs:performance.now()-start,quality:atlas.erRouteQuality,failures:atlas.erRouteFailures},null,2));
}finally{await server.close();}
