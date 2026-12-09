import {describe,expect,it} from 'vitest';
import type {CodeLocation,Snapshot} from '../contracts';
import {buildTraceModel,reaches,scopeIds} from './traceLevels';

const el=(id:string,aspect:string,elementType:string,children:string[]=[])=>({id,aspect,elementType,title:id+' title',status:'draft',parent:null,children,tags:[],sourcePath:id});
const rel=(id:string,source:string,target:string,relationshipType:string,metadata?:unknown)=>({id,source,target,relationshipType,origin:'relationship',metadata});
const snapshot=(relationships:ReturnType<typeof rel>[]):Snapshot=>({aspects:[{id:'user_scenarios'}],methodology:{},elements:[el('SRC-1','sources','source'),el('HLS-1','user_scenarios','high_level_scenario'),el('MOD-1','modules','module'),el('CA-1','implementation','code_artifact'),el('TC-1','implementation','test_case')],relationships} as unknown as Snapshot);

describe('trace levels',()=>{
  it('uses prepared anchors for a filtered scope instead of including the whole snapshot',()=>{
    const s=snapshot([rel('r1','CA-1','MOD-1','implements'),rel('r2','MOD-1','TC-1','tested_by')]);
    expect([...scopeIds(s,'Whole project',['MOD-1'])].sort()).toEqual(['CA-1','MOD-1','TC-1']);
    expect([...scopeIds(s,'Whole project',[])]).toEqual([]);
  });
  const location=(path:string,extra:Partial<CodeLocation>={}):CodeLocation=>({path,startLine:1,endLine:1,origin:'binding',inferred:false,availability:'present',...extra});
  it('counts actual host code locations as code and test evidence, once per required slot',()=>{
    const s=snapshot([]),ids=scopeIds(s,'Whole project');
    const implementations=[{id:'MOD-1',codeLocations:[location('src/checkout.py'),location('src/checkout.py'),location('tests/test_checkout.py')]}];
    const model=buildTraceModel(s,ids,implementations);
    expect(model.items.component[0]).toMatchObject({present:2,required:2,gap:false});
    expect(buildTraceModel(s,ids,[{id:'MOD-1',codeLocations:[location('src/checkout.py')]}]).items.component[0]).toMatchObject({present:1,missing:[{levels:['test']}],gap:true});
    const mixed=snapshot([rel('r1','CA-1','MOD-1','implements')]);
    expect(buildTraceModel(mixed,ids,implementations).items.component[0].present).toBe(2);
  });
  it.each(['tests/test_checkout.py','src/checkout.test.ts','src/checkout.spec.tsx','checkout_test.rs','e2e/checkout.ts','src/CheckoutTest.java','tests\\checkout.py'])('recognises a test binding at %s',path=>{
    const s=snapshot([]);
    expect(buildTraceModel(s,new Set(['MOD-1']),[{id:'MOD-1',codeLocations:[location(path)]}]).items.component[0].missing.map(m=>m.label)).toEqual(['code']);
  });
  it('does not count missing, unverified, inferred or declared locations as implements bindings',()=>{
    const s=snapshot([]);
    const model=buildTraceModel(s,new Set(['MOD-1']),[{id:'MOD-1',codeLocations:[location('src/missing.py',{availability:'missing'}),location('src/unverified.py',{availability:'unverified'}),location('src/inferred.py',{inferred:true}),location('tests/test_declared.py',{origin:'attribute'})]}]);
    expect(model.items.component[0]).toMatchObject({present:0,required:2,gap:true});
  });
  it('does not include bindings or relationships of deprecated elements in the score',()=>{
    const s=snapshot([rel('r1','CA-1','MOD-1','implements'),rel('r2','MOD-1','TC-1','tested_by')]);
    s.elements=s.elements.map(e=>['CA-1','TC-1'].includes(e.id)?{...e,status:'deprecated'}:e);
    const bindings=[{id:'CA-1',codeLocations:[location('src/code.py')]},{id:'TC-1',codeLocations:[location('tests/test_code.py')]}];
    const model=buildTraceModel(s,scopeIds(s,'MOD-1'),bindings);
    expect(model.items.code).toEqual([]);
    expect(model.items.test).toEqual([]);
    expect(model.total).toMatchObject({present:0,required:2,percent:0});
  });
  it('keeps a shared source or component from pulling unrelated requirements into the selected chain',()=>{
    const s=snapshot([rel('r1','HLS-1','SRC-1','derived_from'),rel('r2','HLS-2','SRC-1','derived_from'),rel('r3','HLS-1','MOD-1','applies_to'),rel('r4','HLS-2','MOD-1','applies_to'),rel('r5','CA-1','MOD-1','implements')]);
    s.elements.push(el('HLS-2','user_scenarios','high_level_scenario'));
    expect([...scopeIds(s,'HLS-1')].sort()).toEqual(['CA-1','HLS-1','MOD-1','SRC-1']);
  });
  it('counts gaps and required links per level and in total',()=>{
    const s=snapshot([rel('r1','HLS-1','SRC-1','derived_from'),rel('r2','CA-1','HLS-1','implements')]);
    const model=buildTraceModel(s,scopeIds(s,'Whole project'));
    expect(model.items.requirement[0]).toMatchObject({id:'HLS-1',present:2,required:3,gap:true});
    expect(model.items.requirement[0].missing.map(m=>m.label)).toEqual(['test']);
    expect(model.scores.find(x=>x.level==='source')).toMatchObject({present:1,required:1,percent:100});
    expect(model.total.present).toBe(model.scores.reduce((n,x)=>n+x.present,0));
    expect(model.total.required).toBe(model.scores.reduce((n,x)=>n+x.required,0));
  });
  it('sorts gaps to the top and flags suspect links',()=>{
    const s=snapshot([rel('r1','HLS-1','SRC-1','derived_from',{suspect:true}),rel('r2','CA-1','HLS-1','implements'),rel('r3','HLS-1','TC-1','tested_by')]);
    const model=buildTraceModel(s,scopeIds(s,'Whole project'));
    expect(model.items.requirement[0]).toMatchObject({gap:false,suspect:true});
    expect(model.items.test[0].gap).toBe(false);
    expect(model.items.component[0].gap).toBe(true);
  });
  it('scopes an element to the chain it is traced to, and reaches code through a component',()=>{
    const s=snapshot([rel('r1','HLS-1','MOD-1','applies_to'),rel('r2','CA-1','MOD-1','implements')]);
    expect([...scopeIds(s,'HLS-1')].sort()).toEqual(['CA-1','HLS-1','MOD-1']);
    expect(reaches(s,'HLS-1','CA-1')).toBe(true);
    expect(reaches(s,'HLS-1','TC-1')).toBe(false);
  });
  it('leaves deprecated elements out of the columns and the score',()=>{
    const s=snapshot([rel('r1','HLS-1','SRC-1','derived_from')]);
    s.elements=s.elements.map(e=>e.id==='TC-1'?{...e,status:'deprecated'}:e);
    const model=buildTraceModel(s,scopeIds(s,'Whole project'));
    expect(model.items.test).toEqual([]);
    expect(model.scores.find(x=>x.level==='test')).toMatchObject({required:0,percent:null});
  });
  it('gives a component with an @implements code binding and a test binding no gap, and does not count a deprecated element',()=>{
    const bound=(id:string,source:string,target:string,relationshipType:string)=>({...rel(id,source,target,relationshipType),origin:'code'});
    const s=snapshot([bound('b1','CA-1','MOD-1','implements'),bound('b2','TC-1','MOD-1','tested_by')]);
    const model=buildTraceModel(s,scopeIds(s,'MOD-1'));
    expect(model.items.component[0]).toMatchObject({id:'MOD-1',present:2,required:2,gap:false,missing:[]});
    expect(model.scores.find(x=>x.level==='component')).toMatchObject({present:2,required:2,percent:100,gaps:0});
    s.elements=s.elements.map(e=>e.id==='CA-1'?{...e,status:'deprecated'}:e);
    const after=buildTraceModel(s,scopeIds(s,'MOD-1'));
    expect(after.items.code).toEqual([]);
    expect(after.items.component[0]).toMatchObject({present:1,required:2,gap:true});
    expect(after.scores.find(x=>x.level==='code')).toMatchObject({required:0,percent:null});
  });
});
