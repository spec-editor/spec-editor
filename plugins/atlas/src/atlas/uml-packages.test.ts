import { expect,test } from 'vitest';
import type { CodeLocation, UmlElement } from '../contracts';
import { buildAtlas } from './model';

const location=(path:string):CodeLocation=>({path,startLine:1,endLine:null,origin:'declared',inferred:false,availability:'present'});
const element=(id:string,extra:Partial<UmlElement>={}):UmlElement=>({id,name:id,aspect:'modules',kind:'component',stereotype:null,parent:'MOD-1',properties:[],operations:[],codeLocations:[],...extra});
const aspects=[{id:'modules',title:'Modules',defaultDiagram:'class',elementTypes:[],elementCount:0,kernelAdded:false}];
const build=(components:UmlElement[],relationships:{source:string;target:string}[]=[])=>buildAtlas({jobId:1,viewport:{width:900,height:650},aspects,elements:[element('MOD-1',{kind:'package',parent:null}),...components],relationships});

/** @implements REQ-413 @implements REQ-414 */
test('more than 20 components are grouped into packages by code folder @uml-nested-packages',()=>{
  const components=Array.from({length:24},(_,i)=>element(`COM-${i}`,{codeLocations:[location(`src/${i<12?'a':'b'}/f${i}.ts`)]}));
  const atlas=build(components);
  const children=atlas.tiles['MOD-1'].children.map(id=>atlas.tiles[id]);
  expect(children.map(t=>t.name).sort()).toEqual(['a','b']);
  expect(children.every(t=>t.groupKind==='package'&&t.count===12)).toBe(true);
});

test('components without folders fall back to dependency clusters named after the largest member @uml-package-collapse',()=>{
  const components=Array.from({length:22},(_,i)=>element(`COM-${i}`));
  const links=[['COM-0','COM-1'],['COM-0','COM-2'],['COM-0','COM-3'],['COM-10','COM-11'],['COM-10','COM-12']].map(([source,target])=>({source,target}));
  const atlas=build(components,links);
  const packages=atlas.tiles['MOD-1'].children.map(id=>atlas.tiles[id]).filter(t=>t.groupKind==='package');
  expect(packages.map(t=>t.name).sort()).toEqual(['COM-0','COM-10']);
});

test('20 or fewer components stay a flat grid @uml-small-frame',()=>{
  const atlas=build(Array.from({length:20},(_,i)=>element(`COM-${i}`,{codeLocations:[location(`src/${i%2}/f.ts`)]})));
  expect(atlas.tiles['MOD-1'].children.every(id=>atlas.tiles[id].sourceId!==null)).toBe(true);
});
