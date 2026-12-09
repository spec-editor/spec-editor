import {expect,test} from 'vitest';
import {readFileSync} from 'node:fs';
import type {Frame,PreparedView,UmlDocument} from '../contracts';
import {initialNavigation} from '../navigation/state';
import {buildAtlas} from '../atlas/model';
import {visibleAtlas} from '../atlas/visibility';
import {scopeIndex,lensIndex} from './scope';
import {preparedContext} from './prepared-context';

const uml:UmlDocument={profileId:'test',standard:'UML',sourceRevision:'r',diagnostics:[],elements:[
 {id:'A',name:'Owner',aspect:'data',kind:'class',parent:null,stereotype:null,operations:[],codeLocations:[],properties:[{id:'F',sourceElementId:'F',name:'field',typeName:null,constraints:[]}]},
 {id:'F',name:'field',aspect:'data',kind:'property',parent:'A',stereotype:null,operations:[],codeLocations:[],properties:[]},
 {id:'B',name:'Other',aspect:'data',kind:'class',parent:null,stereotype:null,operations:[],codeLocations:[],properties:[]},
],relationships:['r1','r2'].map(sourceRecordId=>({sourceRecordId,source:'A',target:'B',kind:'association',label:'references'}))};
const viewport={width:900,height:650};
const atlas=buildAtlas({jobId:1,aspects:[{id:'data',title:'Data',defaultDiagram:'class',elementCount:3,elementTypes:['entity','field'],kernelAdded:false}],elements:uml.elements,viewport});
const template:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/scenario-context.json',import.meta.url),'utf8'));
const frame=(elementIds:string[],relationshipIds:string[]=[]):Frame=>({...initialNavigation.current,scope:{kind:'prepared',viewId:template.id},preparedView:{...template,scope:{...template.scope,elementIds,relationshipIds}}});
const empty={expanded:new Set<string>(),detailed:new Set<string>()};

test('scope retains owner context for fields, counts canonical members, and never changes geometry',()=>{
 const before=JSON.stringify(atlas),scope=scopeIndex(atlas,frame(['F']))!;
 expect(scope.tiles.has('A')).toBe(true);expect(scope.tiles.has('B')).toBe(false);
 expect(scope.counts.get('@aspect:data')).toBe(1);
 const visible=visibleAtlas(atlas,uml,{x:30,y:30,zoom:2},viewport,empty,undefined,undefined,scope);
 expect([...visible.visibleElementIds]).toEqual(['F']);
 expect(visible.tiles.find(t=>t.tile.id==='A')?.contextOnly).toBe(true);expect(visible.links).toHaveLength(0);
 expect(JSON.stringify(atlas)).toBe(before);
});

test('only explicitly supplied relationship records render and empty scope has no inferred findings',()=>{
 const scope=scopeIndex(atlas,frame(['A','B'],['r2']))!;
 const visible=visibleAtlas(atlas,uml,{x:30,y:30,zoom:2},viewport,empty,undefined,undefined,scope);
 expect(visible.links[0].recordIds).toEqual(['r2']);
 const zero=scopeIndex(atlas,frame([]))!;
 const none=visibleAtlas(atlas,uml,{x:30,y:30,zoom:2},viewport,empty,undefined,undefined,zero);
 expect(none.tiles).toHaveLength(1);expect(none.tiles[0].scopeCount).toBe(0);expect(none.visibleElementIds.size).toBe(0);expect(none.links).toHaveLength(0);
});

test('lens annotations are supplied independently of scope and unannotated objects stay unannotated',()=>{
 const context={preparedView:template,lensId:'demo-review'};
 const marks=lensIndex(context);
 expect(marks.get('CA-030')?.state.id).toBe('unknown');expect(marks.has('STE-041')).toBe(false);
 expect(lensIndex({...context,lensId:null}).size).toBe(0);
 expect(lensIndex({...context,lensId:'demo-focus'}).has('CA-038')).toBe(true);
});

test('all code occurrences stay eligible while ancestor counts count canonical IDs once',()=>{
 const code=buildAtlas({jobId:1,viewport,aspects:[{id:'implementation',title:'Code',defaultDiagram:'class',elementCount:1,elementTypes:[],kernelAdded:false}],elements:[{id:'CA-1',name:'Code',aspect:'implementation',kind:'artifact',parent:null,stereotype:null,operations:[],properties:[],codeLocations:['src/server.ts','packages/client.ts'].map(path=>({path,startLine:null,endLine:null,origin:'declared',inferred:false,availability:'unverified'}))}]});
 const scope=scopeIndex(code,frame(['CA-1']))!;
 expect(Object.values(code.tiles).filter(t=>t.sourceId==='CA-1'&&scope.tiles.has(t.id))).toHaveLength(2);
 expect(scope.counts.get('@aspect:implementation')).toBe(1);
});

test('producer context exports captured identity, selection, scope definition, and the independent lens',()=>{
 const state={...frame(['A','B'],['r2']),selection:{kind:'links' as const,ids:['r2'],anchorId:'A'},lensId:'demo-review'};
 const context=preparedContext({sourcePath:'/project',revision:'captured'},state);
 expect(context.selectedElementIds).toEqual(['A']);expect(context.selectedRelationshipIds).toEqual(['r2']);
 expect(context.sourceRevision).toBe('captured');expect(context.scope.kind).toBe('prepared');expect(context.lensId).toBe('demo-review');
 expect(preparedContext({sourcePath:'/project',revision:'captured'},{...state,scope:{kind:'project'}}).scope).toEqual({kind:'project'});
});
