import {hostColor} from '../embedding/palette';
import { BaseEdge, EdgeLabelRenderer, type Edge, type EdgeProps } from '@xyflow/react';
import type { Bounds } from '../atlas/model';
import type { UmlRelationshipKind,ErRelationship,Point } from '../contracts';
import {umlPath} from './uml-path';
import {ErEdge} from './ErEdge';

export type UmlEdgeData=Record<string,unknown>&{generic?:boolean;relationshipIds:string[];kind:UmlRelationshipKind;notation?:'bpmn';from:Bounds;to:Bounds;zoom:number;interactive:boolean;inspect:()=>void;offset?:number;compactLabel?:boolean;er?:ErRelationship;dataNotation?:'crowFoot'|'uml';sourceFieldRow?:number;targetFieldRow?:number;route?:Point[];labelPoint?:Point;labelAnchor?:Point;labelHidden?:boolean};
export type UmlCanvasEdge=Edge<UmlEdgeData,'uml'>;

export function UmlEdge(props:EdgeProps<UmlCanvasEdge>) {
  const {id,data,label,selected,source,target}=props;
  if(data?.er)return <ErEdge {...props}/>;
  if(!data) return null;
  const {from:a,to:b,zoom}=data;
  let {start,end,path}=umlPath(a,b);
  if(data.notation==='bpmn'){
    if(b.y>=a.y+a.height){
      start={x:a.x+a.width/2,y:a.y+a.height};end={x:b.x+b.width/2,y:b.y};
      const middle=(start.y+end.y)/2;path=`M${start.x},${start.y} L${start.x},${middle} L${end.x},${middle} L${end.x},${end.y}`;
    }else{
      start={x:a.x+a.width,y:a.y+a.height*.35};end={x:b.x+b.width,y:b.y+b.height*.65};
      const right=Math.max(start.x,end.x)+Math.max(a.width,b.width)*.12;
      path=`M${start.x},${start.y} L${right},${start.y} L${right},${end.y} L${end.x},${end.y}`;
    }
  }
  if(data.notation==='bpmn'&&data.route?.length){start=data.route[0];end=data.route[data.route.length-1];path=data.route.map((p,i)=>`${i?'L':'M'}${p.x},${p.y}`).join(' ');}
  const marker=`uml-open-${encodeURIComponent(id).replaceAll('%','')}`;
  const unit=1/zoom;
  let labelX=data.labelPoint?.x??(start.x+end.x)/2,labelY=data.labelPoint?.y??(start.y+end.y)/2;
  if(data.offset&&data.notation!=='bpmn'&&a!==b){
    if(Math.abs(a.x-b.x)>Math.abs(a.y-b.y)){
      labelY+=data.offset;const middle=(start.x+end.x)/2;
      path=`M${start.x},${start.y} C${middle},${start.y+data.offset*1.33} ${middle},${end.y+data.offset*1.33} ${end.x},${end.y}`;
    }else{
      labelX+=data.offset;const middle=(start.y+end.y)/2;
      path=`M${start.x},${start.y} C${start.x+data.offset*1.33},${middle} ${end.x+data.offset*1.33},${middle} ${end.x},${end.y}`;
    }
  }
  const labelStyle={transform:`translate(-50%,-50%) translate(${labelX}px,${labelY}px) scale(${unit})`};
  return <g data-testid="uml-edge" data-notation={data.generic?'generic':data.notation??'uml'} data-edge-id={id} data-from-id={source} data-to-id={target} data-uml-edge-kind={data.kind} data-record-count={data.relationshipIds.length} data-record-ids={JSON.stringify(data.relationshipIds)}>
    <defs><marker id={marker} markerUnits="userSpaceOnUse" markerWidth={9*unit} markerHeight={9*unit} viewBox="0 0 9 9" refX="8" refY="4.5" orient="auto"><path d={data.notation==='bpmn'||data.generic?'M1 1 L8 4.5 L1 8 Z':'M1 1 L8 4.5 L1 8'} fill={data.notation==='bpmn'||data.generic?hostColor('#456675'):'none'} stroke={hostColor('#456675','stroke')} strokeWidth="1.25" /></marker></defs>
    {data.labelPoint&&data.labelAnchor&&!data.labelHidden&&<path className="uml-label-leader" d={`M${data.labelAnchor.x},${data.labelAnchor.y} L${labelX},${labelY}`} fill="none" stroke={hostColor('#90a7b5','stroke')} strokeWidth={.8*unit} strokeDasharray={`${2*unit} ${2*unit}`} pointerEvents="none"/>}
    <BaseEdge id={id} path={path} markerEnd={data.kind==='association'?undefined:`url(#${marker})`} style={{stroke:selected?hostColor('#087f8c'):hostColor('#90a7b5'),strokeWidth:1.25*unit,strokeDasharray:!data.generic&&data.kind==='dependency'?`${5*unit} ${4*unit}`:undefined}} interactionWidth={18*unit} />
    {label && !data.labelHidden && <EdgeLabelRenderer>{data.interactive?<button data-edge-label-id={id} className="uml-edge-label nodrag nopan" title={String(label)} aria-label={data.notation==='bpmn'?`Inspect Sequence flow ${source} to ${target}`:`Inspect ${String(label)}`} onClick={event=>{event.stopPropagation();data.inspect();}} style={labelStyle}>{data.compactLabel?'⋯':String(label)}</button>:<span data-edge-label-id={id} className="uml-edge-label" style={{...labelStyle,pointerEvents:'none'}}>{String(label)}</span>}</EdgeLabelRenderer>}
  </g>;
}
