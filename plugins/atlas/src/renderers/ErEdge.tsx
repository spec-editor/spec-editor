import {hostColor} from '../embedding/palette';
import {BaseEdge,EdgeLabelRenderer,type EdgeProps} from '@xyflow/react';
import type {UmlCanvasEdge} from './UmlEdge';

export function crowFootBound(multiplicity:string|null):'zeroOne'|'one'|'zeroMany'|'oneMany'|null {
  if(multiplicity==='0..1')return 'zeroOne';if(multiplicity==='1'||multiplicity==='1..1')return 'one';
  if(multiplicity==='*'||multiplicity==='0..*')return 'zeroMany';if(multiplicity==='1..*')return 'oneMany';return null;
}
function terminal(kind:ReturnType<typeof crowFootBound>,x:number,y:number,angle:number,unit:number){
  if(!kind)return null;
  const many=kind.endsWith('Many'),zero=kind.startsWith('zero');
  return <g transform={`translate(${x} ${y}) rotate(${angle}) scale(${unit})`} className="er-terminal" data-cardinality={kind} stroke="currentColor" strokeWidth="1.3" fill="none">
    {many?<path d="M0 -6 L12 0 L0 6 M0 0 L12 0"/>:<path d="M5 -6 L5 6"/>}
    {zero?<circle cx="19" cy="0" r="4" fill={hostColor('white','background-color')}/>:<path d="M19 -6 L19 6"/>}
  </g>;
}
export function ErEdge({id,data,selected,source,target}:EdgeProps<UmlCanvasEdge>){
  if(!data?.er)return null;const r=data.er,{from:a,to:b,zoom}=data,unit=1/zoom,offset=data.offset??0;
  const fieldSource=data.sourceFieldRow!==undefined&&data.sourceFieldRow>=0,fieldTarget=data.targetFieldRow!==undefined&&data.targetFieldRow>=0;
  const horizontal=fieldSource||fieldTarget||Math.abs(a.x-b.x)>Math.abs(a.y-b.y);
  let start={x:a.x+(a.x<=b.x?a.width:0),y:a.y+a.height/2},end={x:b.x+(a.x<=b.x?0:b.width),y:b.y+b.height/2};
  let startAngle=a.x<=b.x?0:180,endAngle=a.x<=b.x?180:0,path:string;
  if(source===target){
    start={x:a.x+a.width,y:a.y+a.height*.3};end={x:a.x+a.width,y:a.y+a.height*.7};startAngle=0;endAngle=0;
    const right=a.x+a.width+Math.max(50*unit,a.width*.3)+Math.abs(offset);path=`M${start.x},${start.y} L${right},${start.y} L${right},${end.y} L${end.x},${end.y}`;
  }else if(horizontal){
    if(fieldSource)start.y=a.y+(112+data.sourceFieldRow!*32)*a.width/320;
    if(fieldTarget)end.y=b.y+(112+data.targetFieldRow!*32)*b.width/320;
    start.y+=Math.max(-a.height*.3,Math.min(a.height*.3,offset));end.y+=Math.max(-b.height*.3,Math.min(b.height*.3,offset));const middle=(start.x+end.x)/2;
    path=`M${start.x},${start.y} L${middle},${start.y} L${middle},${end.y} L${end.x},${end.y}`;
  }else{
    start={x:a.x+a.width/2+offset,y:a.y+(a.y<=b.y?a.height:0)};end={x:b.x+b.width/2+offset,y:b.y+(a.y<=b.y?0:b.height)};startAngle=a.y<=b.y?90:270;endAngle=a.y<=b.y?270:90;
    const middle=(start.y+end.y)/2;path=`M${start.x},${start.y} L${start.x},${middle} L${end.x},${middle} L${end.x},${end.y}`;
  }
  if(data.route?.length){
    const points=data.route;start=points[0];end=points.at(-1)!;
    startAngle=Math.atan2(points[1].y-start.y,points[1].x-start.x)*180/Math.PI;
    endAngle=Math.atan2(points.at(-2)!.y-end.y,points.at(-2)!.x-end.x)*180/Math.PI;
    path=points.map((p,i)=>`${i?'L':'M'}${p.x},${p.y}`).join(' ');
  }
  const marker=`er-${encodeURIComponent(id).replaceAll('%','')}`,diamond=r.kind==='aggregation'||r.kind==='composition',association=['association','aggregation','composition'].includes(r.kind);
  const crow=data.dataNotation!=='uml'&&r.kind==='association';
  const markerEnd=r.kind==='generalization'?`url(#${marker}-triangle)`:r.kind==='dependency'||!crow&&r.targetNavigable===true?`url(#${marker}-arrow)`:undefined;
  const markerStart=diamond?`url(#${marker}-diamond)`:!crow&&r.sourceNavigable===true?`url(#${marker}-arrow-start)`:undefined;
  const color=selected?hostColor('#087f8c'):hostColor('#678594');
  const sourceCard=crowFootBound(r.sourceMultiplicity),targetCard=crowFootBound(r.targetMultiplicity);
  let labelX=source===target?a.x+a.width+Math.max(50*unit,a.width*.3)+Math.abs(offset):(start.x+end.x)/2,labelY=(start.y+end.y)/2;
  if(data.route){
    const segments=data.route.slice(1).map((p,i)=>({a:data.route![i],b:p,length:Math.abs(p.x-data.route![i].x)+Math.abs(p.y-data.route![i].y)}));
    const segment=segments.sort((a,b)=>b.length-a.length)[0];if(segment){labelX=(segment.a.x+segment.b.x)/2;labelY=(segment.a.y+segment.b.y)/2;}
  }
  if(data.labelPoint){labelX=data.labelPoint.x;labelY=data.labelPoint.y;}
  const endLabel=(x:number,y:number,angle:number,multiplicity:string|null,role:string|null,card:ReturnType<typeof crowFootBound>,navigable:boolean|null)=>{
    const radians=angle*Math.PI/180,dx=Math.cos(radians),dy=Math.sin(radians);
    const text=[role,(!crow||!card)?multiplicity:null].filter(Boolean).join(' · ');
    return <>{association&&crow&&!data.compactLabel&&terminal(card,x,y,angle,unit)}{!crow&&association&&navigable===false&&!data.compactLabel&&<g stroke={color} strokeWidth={1.3*unit}><path d={`M${x-4*unit},${y-4*unit} l${8*unit},${8*unit} m${-8*unit},0 l${8*unit},${-8*unit}`}/></g>}
      {association&&text&&!data.compactLabel&&<text className="er-end-label" x={x+dx*32*unit+(dy?8*unit:0)} y={y+dy*32*unit+(dy?0:-9*unit)} fontSize={10*unit} textAnchor={dx<-.5?'end':'start'} fill={color}>{text}</text>}</>;
  };
  return <g data-testid="uml-edge" data-notation="er" data-edge-id={id} data-from-id={r.sourceEndpointId} data-to-id={r.targetEndpointId} data-source-entity={r.source} data-target-entity={r.target} data-er-kind={r.kind} data-record-count={data.relationshipIds.length} data-record-ids={JSON.stringify(data.relationshipIds)} data-source-multiplicity={r.sourceMultiplicity??'unspecified'} data-target-multiplicity={r.targetMultiplicity??'unspecified'} style={{color}}>
    <defs>
      <marker id={marker+'-triangle'} markerUnits="userSpaceOnUse" markerWidth={14*unit} markerHeight={12*unit} viewBox="0 0 14 12" refX="13" refY="6" orient="auto"><path d="M1 1 L13 6 L1 11 Z" fill={hostColor('white','background-color')} stroke={color}/></marker>
      <marker id={marker+'-arrow'} markerUnits="userSpaceOnUse" markerWidth={10*unit} markerHeight={10*unit} viewBox="0 0 10 10" refX="9" refY="5" orient="auto"><path d="M1 1 L9 5 L1 9" fill="none" stroke={color}/></marker>
      <marker id={marker+'-arrow-start'} markerUnits="userSpaceOnUse" markerWidth={10*unit} markerHeight={10*unit} viewBox="0 0 10 10" refX="1" refY="5" orient="auto"><path d="M9 1 L1 5 L9 9" fill="none" stroke={color}/></marker>
      <marker id={marker+'-diamond'} markerUnits="userSpaceOnUse" markerWidth={18*unit} markerHeight={12*unit} viewBox="0 0 18 12" refX="1" refY="6" orient="auto"><path d="M1 6 L9 1 L17 6 L9 11 Z" fill={r.kind==='composition'?color:hostColor('white','background-color')} stroke={color}/></marker>
    </defs>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} markerStart={markerStart} style={{stroke:color,strokeWidth:(selected?1.8:1.3)*unit,strokeDasharray:r.kind==='dependency'?`${5*unit} ${4*unit}`:undefined}} interactionWidth={18*unit}/>
    {endLabel(start.x,start.y,startAngle,r.sourceMultiplicity,r.sourceRole,sourceCard,r.sourceNavigable)}
    {endLabel(end.x,end.y,endAngle,r.targetMultiplicity,r.targetRole,targetCard,r.targetNavigable)}
    {!data.labelHidden&&<EdgeLabelRenderer><button className="uml-edge-label er-link-label nodrag nopan" style={{transform:`translate(-50%,-50%) translate(${labelX}px,${labelY}px) scale(${unit})`}} aria-label={`Inspect ER ${r.relationshipType} ${r.sourceEndpointId} to ${r.targetEndpointId}`} title={`${r.sourceEndpointId} → ${r.targetEndpointId} · ${r.relationshipType} · role: ${r.role} · source ${r.sourceMultiplicity??'not specified'} / target ${r.targetMultiplicity??'not specified'}`} onClick={event=>{event.stopPropagation();data.inspect();}}>{data.compactLabel?'⋯':r.relationshipType}{!data.compactLabel&&data.relationshipIds.length>1?` · ${data.relationshipIds.length}`:''}</button></EdgeLabelRenderer>}
  </g>;
}
