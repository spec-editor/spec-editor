import {expect,test} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import {ReactFlowProvider,type NodeProps} from '@xyflow/react';
import type {UmlElement} from '../contracts';
import {UmlNode,type UmlCanvasNode} from './UmlNode';

function markup(stereotype:string,zoom:number,expanded=false) {
  const element:UmlElement={id:'MOD-1',name:'Module',aspect:'modules',kind:'component',stereotype,parent:null,properties:[],operations:[],codeLocations:[]};
  const props={id:element.id,data:{element,tile:{id:element.id,sourceId:element.id,name:element.name,aspect:element.aspect,kind:element.kind,parent:'@aspect:modules',children:['COM-1'],count:2,depth:1,viewGroup:false,bounds:{x:0,y:0,width:280*zoom,height:175*zoom},unitWidth:280,unitHeight:175},expanded,detail:false,effectiveZoom:zoom,color:'#1685bb',selection:null,open:()=>{},selectMember:()=>{}}} as unknown as NodeProps<UmlCanvasNode>;
  return renderToStaticMarkup(<ReactFlowProvider><UmlNode {...props}/></ReactFlowProvider>);
}

/** @implements REQ-340 @implements REQ-382 */
test('subsystem cards keep a stronger border and readable child count across zoom levels',()=>{
  for(const zoom of [.4,.7,1]) {
    const subsystem=markup('subsystem',zoom),component=markup('component',zoom);
    expect(subsystem).toContain('«subsystem»');
    expect(subsystem).toContain('data-spec-id="REQ-382"');
    expect(subsystem).toContain(`border-width:${2.5/zoom}px`);
    expect(subsystem).toContain('title="1 nested elements"');
    expect(subsystem).toContain('aria-label="1 nested elements"');
    expect(subsystem).toMatch(/<button class="uml-chip[^>]*>.*<span>1<\/span><\/button>/);
    expect(subsystem).not.toMatch(/<span>1 nested/);
    expect(subsystem).toMatch(/class="uml-footer"[^>]*>(<button class="uml-open[^>]*>.*<\/button>)?<button class="uml-chip/);
    expect(subsystem.includes('Explore detail')).toBe(zoom>=.7);
    expect(component).toContain('«component»');
    expect(component).toContain(`border-width:${1.25/zoom}px`);
    expect(component).not.toContain('uml-subsystem');
    expect(component).not.toContain('uml-chip');
  }
});

/**
 * Updated for the folder-style package tile: reason REQ-414, SRC-BUG-1584.
 * @implements REQ-414 @implements REQ-449 @implements REQ-450
 */
test('package tile reads as a folder and labels its count in place',()=>{
  const props={id:'p',data:{element:null,tile:{id:'p',sourceId:null,groupKind:'package',name:'Pkg',aspect:'modules',kind:'package',parent:null,children:['x'],count:42,depth:0,viewGroup:false,bounds:{x:0,y:0,width:280,height:175},unitWidth:280,unitHeight:175},expanded:false,detail:false,effectiveZoom:1,color:'#1685bb',selection:null,open:()=>{},selectMember:()=>{}}} as unknown as NodeProps<UmlCanvasNode>;
  const html=renderToStaticMarkup(<ReactFlowProvider><UmlNode {...props}/></ReactFlowProvider>);
  expect(html).toContain('data-spec-id="REQ-414"');
  expect(html).toContain('uml-package');
  expect(html).toMatch(/class="uml-name"[^>]*>Pkg\/<\/div>/);
  expect(html).toContain('Explore package');
  expect(html).toMatch(/class="uml-package-count">42 elements<\/span>/);
  expect(html).not.toContain('class="uml-count"');
  expect(html).not.toContain('uml-chip');
});

/** @implements REQ-383 */
test('subsystem frame puts the standard keyword before its name',()=>{
  const frame=markup('subsystem',1,true);
  expect(frame).toContain('data-spec-id="REQ-383"');
  expect(frame).toContain('data-expanded="true"');
  expect(frame).toMatch(/class="uml-stereotype"[^>]*>«subsystem»<\/div><div class="uml-name"[^>]*>Module<\/div>/);
  expect(frame).not.toContain('nested elements');
});

/** @implements REQ-340 */
test('subsystem renderer preserves custom stereotype qualification',()=>{
  expect(markup('spec::service',1)).toContain('«spec::service»');
});
