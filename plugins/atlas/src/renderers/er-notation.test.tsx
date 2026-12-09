import {expect,test} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import {ReactFlowProvider,Position,type EdgeProps} from '@xyflow/react';
import type {ErRelationship} from '../contracts';
import {ErEdge} from './ErEdge';
import type {UmlCanvasEdge} from './UmlEdge';
function markup(kind:ErRelationship['kind'],notation:'crowFoot'|'uml'='uml'){
  const relation:ErRelationship={sourceRecordId:'r',source:'A',target:'B',sourceEndpointId:'A',targetEndpointId:'B',relationshipType:kind,role:'role',kind,sourceMultiplicity:'0..1',targetMultiplicity:'1..*',sourceRole:null,targetRole:null,sourceNavigable:null,targetNavigable:null,methodologyCardinality:null};
  const props={id:'e',source:'A',target:'B',selected:false,sourceX:0,sourceY:0,targetX:100,targetY:0,sourcePosition:Position.Right,targetPosition:Position.Left,data:{relationshipIds:['r'],kind:'association',er:relation,dataNotation:notation,from:{x:0,y:0,width:100,height:100},to:{x:300,y:0,width:100,height:100},zoom:1,interactive:true,inspect:()=>{}}} as EdgeProps<UmlCanvasEdge>;
  return renderToStaticMarkup(<ReactFlowProvider><svg><ErEdge {...props}/></svg></ReactFlowProvider>);
}
test('association, composition, aggregation, inheritance and dependency use distinct standard terminals',()=>{
  expect(markup('association')).not.toContain('marker-end="url');expect(markup('association')).not.toContain('marker-start="url');
  expect(markup('association','crowFoot')).toContain('data-cardinality="zeroOne"');expect(markup('association','crowFoot')).toContain('data-cardinality="oneMany"');
  expect(markup('composition')).toContain('marker-start="url(#er-e-diamond)"');expect(markup('composition')).toMatch(/id="er-e-diamond".*?<path[^>]*fill="([^"]+)" stroke="\1"/);
  expect(markup('aggregation')).toMatch(/id="er-e-diamond".*?<path[^>]*fill="var\(--atlas-host-surface,white\)"/);
  expect(markup('generalization')).toContain('marker-end="url(#er-e-triangle)"');
  expect(markup('dependency')).toContain('marker-end="url(#er-e-arrow)"');expect(markup('dependency')).toContain('stroke-dasharray:5 4');
});
