// @vitest-environment jsdom
// @implements WID-131, WID-166, WID-167
import {act,useState} from 'react';
import {createRoot,type Root} from 'react-dom/client';
import {afterEach,expect,test,vi} from 'vitest';
import type {CodeLocation,ElementSummary,PreparedView,Relationship,Selection,Snapshot,UmlDocument} from '../contracts';
import {EditingContext,type EditingController} from '../editing/controller';
import {TraceWorkspace} from './TraceWorkspace';

(globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT=true;

const element=(id:string,aspect:string,elementType:string,status='confirmed'):ElementSummary=>({id,aspect,elementType,title:id+' title',status,parent:null,children:[],tags:[],sourcePath:id+'.md'});
const relationship=(id:string,source:string,target:string):Relationship=>({id,source,target,relationshipType:'implements',origin:'relationship'});
const binding=(path:string):CodeLocation=>({path,startLine:1,endLine:1,origin:'binding',inferred:false,availability:'present'});
const snapshot={
  revision:'r1',aspects:[],methodology:{aspects:[]},
  elements:[element('SRC-1','sources','source'),element('HLS-1','user_scenarios','high_level_scenario'),element('MOD-1','modules','module'),element('MOD-2','modules','module'),element('IMP-1','implementation','code_artifact'),element('TC-1','implementation','test_case'),element('MOD-3','modules','module','deprecated'),element('TC-2','implementation','test_case','deprecated')],
  relationships:[relationship('r1','SRC-1','HLS-1'),relationship('r2','MOD-1','HLS-1'),relationship('r3','MOD-2','HLS-1'),relationship('r4','IMP-1','MOD-2'),relationship('r5','HLS-1','TC-1'),relationship('r6','MOD-3','HLS-1'),relationship('r7','MOD-2','TC-2')],
} as unknown as Snapshot;
const uml={elements:[{id:'MOD-1',codeLocations:[binding('src/checkout.py'),binding('tests/test_checkout.py')]}]} as UmlDocument;
const view={scope:{label:'HLS-1'}} as PreparedView;
let root:Root|undefined,host:HTMLDivElement;
afterEach(async()=>{if(root)await act(async()=>root!.unmount());host?.remove();root=undefined;sessionStorage.clear();vi.restoreAllMocks();});

async function mount(){
  host=document.createElement('div');document.body.append(host);root=createRoot(host);
  await act(async()=>{root!.render(<TraceWorkspace view={view} snapshot={snapshot} uml={uml} selection={null} select={()=>{}}/>);});
}
const get=(id:string)=>host.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
const click=async(id:string)=>act(async()=>get(id).click());

test('a filtered scope selects its first element, preserves card selection and allows closing the inspector',async()=>{
  const selected=vi.fn();
  const filtered={...view,scope:{label:'Whole project'},traces:{anchorIds:['MOD-2']}} as PreparedView;
  const select=(selection:Selection)=>selected(selection);
  host=document.createElement('div');document.body.append(host);root=createRoot(host);
  function Workspace({active=true}:{active?:boolean}){
    const [selection,setSelection]=useState<Selection>(null);
    return <><button data-testid="close" onClick={()=>setSelection(null)}>Close</button><TraceWorkspace view={filtered} snapshot={snapshot} uml={uml} selection={selection} active={active} select={value=>{select(value);setSelection(value);}}/></>;
  }
  await act(async()=>root!.render(<Workspace/>));
  expect(selected).toHaveBeenCalledWith({kind:'element',id:'MOD-2'});
  expect(get('trace-card-MOD-1')).toBeNull();
  expect(get('trace-card-MOD-2')).not.toBeNull();
  selected.mockClear();
  await act(async()=>get('trace-card-IMP-1').querySelector('button')!.click());
  expect(selected).toHaveBeenCalledTimes(1);
  expect(selected).toHaveBeenLastCalledWith({kind:'element',id:'IMP-1'});
  await click('close');
  expect(selected).toHaveBeenCalledTimes(1);
  selected.mockClear();
  await act(async()=>root!.render(<Workspace active={false}/>));
  expect(selected).not.toHaveBeenCalled();
});

test('scores real bindings and model links together and one toggle filters every column and restores the scope',async()=>{
  const errors=vi.spyOn(console,'error');
  await mount();
  expect(get('trace-count').textContent).toBe('6');
  expect(get('trace-score-total').textContent).toBe('90%');
  expect(get('trace-score-links').textContent).toBe('9 / 10 required links');
  expect(get('trace-score-component').dataset).toMatchObject({present:'3',required:'4',gaps:'1'});
  expect(get('trace-card-MOD-1').dataset.gap).toBe('false');
  expect(get('trace-gap-mark-MOD-2').textContent).toBe('Gap: no test');
  expect(get('trace-card-MOD-3')).toBeNull();
  expect(get('trace-card-TC-2')).toBeNull();
  expect(host.querySelectorAll('[data-testid="trace-only-gaps"]')).toHaveLength(1);
  await click('trace-only-gaps');
  expect(get('trace-only-gaps').getAttribute('aria-pressed')).toBe('true');
  expect(get('trace-count').textContent).toBe('1');
  for(const level of ['source','requirement','component','code','test']){
    const expected=level==='component'?1:0;
    expect(get('trace-count-'+level).textContent).toBe(String(expected));
    expect(get('trace-column-'+level).querySelectorAll('[data-testid^="trace-card-"]')).toHaveLength(expected);
  }
  expect(get('trace-score-total').textContent).toBe('90%');
  await click('trace-only-gaps');
  expect(get('trace-only-gaps').getAttribute('aria-pressed')).toBe('false');
  expect(get('trace-count').textContent).toBe('6');
  expect(get('trace-card-MOD-1')).not.toBeNull();
  expect(errors).not.toHaveBeenCalled();
});

test('each score opens columns from matrix mode, scrolls to its own column and moves keyboard focus',async()=>{
  const scroll=vi.fn();
  const original=Object.getOwnPropertyDescriptor(HTMLElement.prototype,'scrollIntoView');
  Object.defineProperty(HTMLElement.prototype,'scrollIntoView',{configurable:true,value:scroll});
  try{
    await mount();
    for(const level of ['source','requirement','component','code','test']){
      await click('trace-mode-matrix');
      expect(get('trace-matrix')).not.toBeNull();
      await click('trace-jump-'+level);
      expect(get('trace-matrix')).toBeNull();
      expect(document.activeElement).toBe(get('trace-column-'+level));
      expect(scroll.mock.contexts.at(-1)).toBe(get('trace-column-'+level));
      expect(scroll).toHaveBeenLastCalledWith({behavior:'smooth',inline:'start',block:'nearest'});
    }
  }finally{
    if(original)Object.defineProperty(HTMLElement.prototype,'scrollIntoView',original);
    else delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
  }
});

// @implements WID-166
test('duplication mode draws each group as one rule joined to its places with conflict marks and follows tree scope and filter',async()=>{
  const selected=vi.fn();
  const loadDuplicationReport=vi.fn(async()=>({
    groups:[
      {
        id:'DUP-1',
        kind:'model_rule',
        title:'Checkout total rounding rule',
        conflict:true,
        conflict_reason:'2 decimals vs integer truncation',
        elements:['MOD-1'],
        code_places:[
          {path:'src/checkout.py',start_line:10,end_line:20},
          {path:'src/checkout_copy.py',start_line:12,end_line:22},
        ],
      },
      {
        id:'DUP-2',
        kind:'code_block',
        title:'Payment retry backoff loop',
        conflict:false,
        elements:['MOD-2','IMP-1'],
        code_places:[
          {path:'src/pay_a.py',start_line:4,end_line:14},
          {path:'src/pay_b.py',start_line:8,end_line:18},
        ],
      },
      {
        id:'DUP-3',
        kind:'model_rule',
        title:'Deprecated rule only',
        conflict:false,
        elements:['MOD-3'],
        code_places:[],
      },
    ],
  }));

  host=document.createElement('div');document.body.append(host);root=createRoot(host);
  await act(async()=>{
    root!.render(<TraceWorkspace view={{scope:{label:'Whole project'}} as PreparedView} snapshot={snapshot} uml={uml} selection={null} select={selected} loadDuplicationReport={loadDuplicationReport}/>);
  });
  expect(loadDuplicationReport).toHaveBeenCalledTimes(1);

  await click('trace-mode-duplication');
  expect(get('trace-mode-duplication').getAttribute('aria-pressed')).toBe('true');
  const dupView=get('trace-duplication');
  expect(dupView).not.toBeNull();
  expect(dupView.getAttribute('data-spec-id')).toBe('WID-166');

  // Both active groups render; deprecated-only DUP-3 is excluded
  expect(get('trace-duplication-group-DUP-1')).not.toBeNull();
  expect(get('trace-duplication-group-DUP-2')).not.toBeNull();
  expect(get('trace-duplication-group-DUP-3')).toBeNull();

  // DUP-1 shows one rule card with conflict mark joined to its element and code places
  expect(get('trace-duplication-rule-DUP-1').textContent).toContain('Checkout total rounding rule');
  expect(get('trace-duplication-conflict-DUP-1').textContent).toContain('Conflict: 2 decimals vs integer truncation');
  expect(get('trace-duplication-element-DUP-1-MOD-1')).not.toBeNull();
  expect(get('trace-duplication-place-DUP-1-0').textContent).toContain('src/checkout.py:10-20');
  expect(get('trace-duplication-place-DUP-1-1').textContent).toContain('src/checkout_copy.py:12-22');

  // DUP-2 has no conflict mark and joins its rule to its elements and two code places
  expect(get('trace-duplication-conflict-DUP-2')).toBeNull();
  expect(get('trace-duplication-element-DUP-2-MOD-2')).not.toBeNull();
  expect(get('trace-duplication-place-DUP-2-0').textContent).toContain('src/pay_a.py:4-14');
  expect(get('trace-duplication-place-DUP-2-1').textContent).toContain('src/pay_b.py:8-18');

  // Clicking a joined element selects it in the shared inspector
  selected.mockClear();
  await act(async()=>get('trace-duplication-element-DUP-2-IMP-1').querySelector('button')!.click());
  expect(selected).toHaveBeenCalledWith({kind:'element',id:'IMP-1'});

  // Narrowing the tree selection / filter to MOD-2 narrows shown groups to DUP-2 only
  const narrowed={scope:{label:'Whole project'},traces:{anchorIds:['MOD-2']}} as PreparedView;
  await act(async()=>{
    root!.render(<TraceWorkspace view={narrowed} snapshot={snapshot} uml={uml} selection={null} select={selected} loadDuplicationReport={loadDuplicationReport}/>);
  });
  expect(get('trace-duplication-group-DUP-1')).toBeNull();
  expect(get('trace-duplication-group-DUP-2')).not.toBeNull();
});

// @implements WID-167
test('duplication group consolidation creates one draft source with acceptance checks for every copy before merge and links it to the group',async()=>{
  const selected=vi.fn();
  const createdCalls:Array<Record<string,unknown>>=[];
  const connectCalls:Array<Record<string,unknown>>=[];
  const methodology={
    aspects:[
      {name:'sources',title:'Sources',element_types:[{name:'source',title:'Source',parent:null}],relationship_types:[{name:'violates',title:'Violates',source_aspects:['sources'],target_aspects:['modules','implementation']}]},
      {name:'modules',title:'Modules',element_types:[{name:'module',title:'Module',parent:null}]},
      {name:'implementation',title:'Implementation',element_types:[{name:'code_artifact',title:'Code',parent:null}]},
    ],
    relationship_types:[],
  };
  const baseSnapshot={
    ...snapshot,
    methodology,
    elements:[...snapshot.elements],
    relationships:[...snapshot.relationships],
  } as unknown as Snapshot;
  const loadDuplicationReport=vi.fn(async()=>({
    groups:[
      {
        id:'DUP-1',
        kind:'model_rule',
        title:'Checkout total rounding rule',
        conflict:true,
        conflict_reason:'2 decimals vs integer truncation',
        elements:['MOD-1'],
        code_places:[
          {path:'src/checkout.py',start_line:10,end_line:20},
          {path:'src/checkout_copy.py',start_line:12,end_line:22},
        ],
      },
    ],
  }));

  function Harness(){
    const [snap,setSnap]=useState<Snapshot>(baseSnapshot);
    const editor={
      pending:false,
      error:'',
      stale:null,
      pins:{},
      createdId:null,
      createdAtNavigation:0,
      deletedId:null,
      clearError:()=>{},
      create:vi.fn(async(input:Record<string,unknown>)=>{
        createdCalls.push(input);
        const newId='SRC-99';
        setSnap(prev=>({
          ...prev,
          revision:'r2',
          elements:[...prev.elements,element(newId,'sources','source','draft')],
        }));
        return newId;
      }),
      update:vi.fn(async()=>true),
      connect:vi.fn(async(input:Record<string,unknown>)=>{
        connectCalls.push(input);
        return true;
      }),
      remove:vi.fn(async()=>true),
      delete:vi.fn(async()=>true),
      pin:vi.fn(async()=>{}),
    } as unknown as EditingController;
    return <EditingContext.Provider value={editor}>
      <TraceWorkspace view={{scope:{label:'Whole project'}} as PreparedView} snapshot={snap} uml={uml} selection={null} select={selected} loadDuplicationReport={loadDuplicationReport}/>
    </EditingContext.Provider>;
  }

  host=document.createElement('div');document.body.append(host);root=createRoot(host);
  await act(async()=>{root!.render(<Harness/>);});
  await click('trace-mode-duplication');

  const btn=get('trace-consolidate-DUP-1');
  expect(btn).not.toBeNull();
  expect(btn.closest('[data-spec-id="WID-167"]')).not.toBeNull();

  await act(async()=>{btn.click();});
  // Allow snapshot state update + connect promise to settle
  await act(async()=>{await new Promise(resolve=>setTimeout(resolve,80));});

  expect(createdCalls).toHaveLength(1);
  const created=createdCalls[0];
  expect(created.aspect).toBe('sources');
  expect(created.elementType).toBe('source');
  expect(created.status).toBe('draft');
  expect(String(created.title)).toContain('DUP-1');
  expect(String(created.title)).toContain('Checkout total rounding rule');
  expect(created.attributes).toMatchObject({
    consolidation:{
      group_id:'DUP-1',
      kind:'model_rule',
      conflict:true,
      elements:['MOD-1'],
      phase_order:['acceptance_checks_for_every_copy','merge_copies'],
    },
  });
  const body=String(created.content??'');
  const step1Idx=body.indexOf('Step 1: Acceptance checks for every copy');
  const step2Idx=body.indexOf('Step 2: Merge copies');
  expect(step1Idx).toBeGreaterThan(-1);
  expect(step2Idx).toBeGreaterThan(step1Idx);
  expect(body).toContain('src/checkout.py:10-20');
  expect(body).toContain('src/checkout_copy.py:12-22');
  expect(body).toContain('MOD-1');

  expect(connectCalls).toHaveLength(1);
  expect(connectCalls[0]).toMatchObject({
    source:'SRC-99',
    target:'MOD-1',
    relationshipType:'violates',
    role:'consolidates DUP-1',
  });
  expect(get('trace-consolidated-source-DUP-1').textContent).toContain('SRC-99');
  expect(selected).toHaveBeenLastCalledWith({kind:'element',id:'SRC-99'});
});
