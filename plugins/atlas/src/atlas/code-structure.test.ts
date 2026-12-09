import { expect,test } from 'vitest';
import type { CodeLocation, UmlElement } from '../contracts';
import { buildAtlas } from './model';

const location=(path:string):CodeLocation=>({path,startLine:1,endLine:null,origin:'declared',inferred:false,availability:'unverified'});
const element=(id:string,extra:Partial<UmlElement>={}):UmlElement=>({id,name:id,aspect:'implementation',kind:'artifact',stereotype:null,parent:null,properties:[],operations:[],codeLocations:[],...extra});

test('code files follow declared paths and multi-file appearances share canonical identity',()=>{
  const elements=[element('CA-1',{codeLocations:[location('src/server.py'),location('packages/client.ts')]}),element('AE-1',{kind:'interface',parent:'CA-1',codeLocations:[location('src/server.py')]}),
    element('TC-1',{stereotype:'spec::testCase'}),element('HOST-1',{kind:'node',stereotype:'spec::host'}),element('CR-1',{stereotype:'spec::changeRequest'})];
  const atlas=buildAtlas({jobId:1,viewport:{width:900,height:650},aspects:[{id:'implementation',title:'Code',defaultDiagram:'class',elementTypes:[],elementCount:5,kernelAdded:false}],elements});
  expect(Object.keys(atlas.elementTiles).sort()).toEqual(elements.map(e=>e.id).sort());
  expect(atlas.tiles['@directory:implementation:src'].name).toBe('src/');
  const file=atlas.tiles['@file:implementation:src/server.py'];
  expect(file.name).toBe('server.py');expect(file.kind).toBe('artifact');
  expect(file.children.map(id=>atlas.tiles[id].sourceId)).toEqual(['CA-1','AE-1']);
  const appearances=Object.values(atlas.tiles).filter(t=>t.sourceId==='CA-1');
  expect(appearances).toHaveLength(2);expect(appearances.filter(t=>t.primary)).toHaveLength(1);
  expect(atlas.tiles[atlas.elementTiles['CA-1']].sourceId).toBe('CA-1');
  expect(atlas.tiles['@implementation:Tests without a code location'].children).toContain('TC-1');
  expect(atlas.tiles['@implementation:Runtime & deployment'].children).toContain('HOST-1');
  expect(atlas.tiles['@implementation:Change requests'].children).toContain('CR-1');
  expect(atlas.tiles['@aspect:implementation'].count).toBe(5);
  expect(elements[1].parent).toBe('CA-1'); // Presentation grouping does not rewrite logical ownership.
});
