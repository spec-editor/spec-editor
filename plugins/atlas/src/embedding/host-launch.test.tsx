// @vitest-environment jsdom
// @implements REQ-233
import {act,type ReactNode} from 'react';
import {createRoot} from 'react-dom/client';
import {afterEach,expect,test,vi} from 'vitest';
import {KnowledgeCanvas} from '../KnowledgeCanvas';
import type {BpmnDocument,ErDocument,PreparedView,Snapshot,UmlDocument} from '../contracts';
import type {KnowledgeSource} from '../sources/knowledge-source';
import type {AtlasResult} from '../atlas/model';

const {flow,workers}=vi.hoisted(()=>({
  flow:{getViewport:()=>({x:0,y:0,zoom:1}),setViewport:vi.fn(async()=>{}),fitView:vi.fn(async()=>{})},
  workers:[] as {onmessage?: (event:{data:AtlasResult})=>void;postMessage:ReturnType<typeof vi.fn>;terminate:ReturnType<typeof vi.fn>}[],
}));
vi.mock('@xyflow/react',async importOriginal=>({
  ...await importOriginal<typeof import('@xyflow/react')>(),
  ReactFlowProvider:({children}:{children:ReactNode})=>children,
  ReactFlow:({children}:{children:ReactNode})=><div>{children}</div>,
  Background:()=>null,MiniMap:()=>null,Controls:()=>null,
  useReactFlow:()=>flow,
}));
vi.mock('../workers/create-worker',()=>({moduleWorker:()=>{
  const worker={postMessage:vi.fn(),terminate:vi.fn()};workers.push(worker);return worker;
}}));

(globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT=true;
afterEach(()=>{workers.length=0;vi.unstubAllGlobals();vi.clearAllMocks();});

test.each([null,undefined])('a prepared traces launch survives layout and initial selection settling from %s to null',async selectedId=>{
  vi.stubGlobal('ResizeObserver',class{observe(){}disconnect(){}});
  await Promise.all([import('../ui/TraceWorkspace'),import('../ui/InvestigationInspector')]);
  const snapshot:Snapshot={
    schemaVersion:1,projectName:'Project',sourcePath:'/project/source',revision:'r1',methodologyName:'test',methodology:{aspects:[]},
    aspects:[],relationships:[],diagnostics:[],
    elements:[{id:'MOD-1',aspect:'modules',elementType:'module',title:'Module',status:'confirmed',parent:null,children:[],tags:[],sourcePath:'MOD-1.md'}],
    capture:{durationMs:0,files:0,parallelWorkers:1,consistency:'consistent',operationReferences:'none',sourceKind:'test'},
  };
  const uml:UmlDocument={profileId:'generic-v1',standard:'test',sourceRevision:'r1',elements:[],relationships:[],diagnostics:[]};
  const bpmn:BpmnDocument={profileId:'test',standard:'test',sourceRevision:'r1',processes:[],diagnostics:[]};
  const er:ErDocument={profileId:'test',sourceRevision:'r1',entities:[],relationships:[],omittedRecords:[],diagnostics:[]};
  const view:PreparedView={
    schemaVersion:1,id:'host-runtime-traces',title:'Project overview',summary:'Operation events',projectId:snapshot.sourcePath,sourceRevision:'r1',requestId:null,
    producer:{name:'Host snapshot',kind:'external',description:'Recorded operations'},
    scope:{label:'Whole project',description:'Recorded operations',completeness:'partial',elementIds:['MOD-1'],relationshipIds:[]},
    initialFocus:null,lenses:[],findings:[],coverage:null,work:null,narration:null,
    traces:{title:'Runtime traces',definition:'Recorded operations',anchorIds:['MOD-1'],paths:[{
      id:'trace-MOD-1',title:'MOD-1 operations',explanation:'Recorded operations',completeness:'partial',evidenceState:'current',elementIds:['MOD-1'],relationshipIds:[],evidence:[],
    }]},
  };
  const source:KnowledgeSource={
    snapshot:async()=>snapshot,uml:async()=>uml,bpmn:async()=>bpmn,er:async()=>er,
    element:vi.fn(async()=>({element:snapshot.elements[0],attributes:{},provenance:null,content:'Module',frontmatter:{}})),
    prepared:async()=>({schemaVersion:1,projectId:snapshot.sourcePath,projectName:'Project',sourceRevision:'r1',fixtures:[{id:view.id,title:view.title,validation:{view,diagnostics:[]}}]}),
    validatePrepared:async()=>({view,diagnostics:[]}),
  };
  const onViewChange=vi.fn(),host=document.createElement('div');document.body.append(host);
  const root=createRoot(host);
  const props={source,chrome:'host' as const,rootId:'@project',representation:'traces' as const,initialView:{viewId:view.id,representation:'traces' as const},onViewChange};
  try{
    await act(async()=>{root.render(<KnowledgeCanvas {...props} selectedId={selectedId}/>);});
    await vi.waitFor(async()=>{
      await act(async()=>{});
      expect(host.querySelector('[data-testid="trace-card-MOD-1"]')).not.toBeNull();
    });
    // Finish the main canvas layout after the prepared launch has resolved.
    // This enables host selection synchronization, which used to clear traces.
    await act(async()=>{workers[0].onmessage!({data:{jobId:1,durationMs:0,atlas:{sourceRevision:'r1',tiles:{},roots:[],elementTiles:{},bounds:{x:0,y:0,width:900,height:650}}}});});
    await act(async()=>{root.render(<KnowledgeCanvas {...props} selectedId={null}/>);});
    const trace=host.querySelector('[data-testid="trace-card-MOD-1"]');
    expect(trace).not.toBeNull();
    expect(trace!.closest('[hidden]')).toBeNull();
    expect(host.querySelector('[data-testid="host-view-report"]')).toBeNull();
    expect(onViewChange.mock.calls).toEqual([[{viewId:view.id,representation:'traces'}]]);
    await act(async()=>{root.render(<KnowledgeCanvas {...props} selectedId="@project"/>);});
    expect(host.querySelector('[data-testid="trace-workspace"]')).toBeNull();
  }finally{
    await act(async()=>{root.unmount();});host.remove();
  }
});
