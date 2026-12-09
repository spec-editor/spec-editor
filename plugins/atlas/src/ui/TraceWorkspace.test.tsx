// @vitest-environment jsdom
// @implements WID-131
import {act,useState} from 'react';
import {createRoot,type Root} from 'react-dom/client';
import {afterEach,expect,test,vi} from 'vitest';
import type {CodeLocation,ElementSummary,PreparedView,Relationship,Selection,Snapshot,UmlDocument} from '../contracts';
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
afterEach(async()=>{if(root)await act(async()=>root!.unmount());host?.remove();root=undefined;vi.restoreAllMocks();});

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
