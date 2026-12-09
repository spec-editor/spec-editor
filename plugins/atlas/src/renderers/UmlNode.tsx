import {hostColor} from '../embedding/palette';
import { memo } from 'react';
import { Handle, Position, type Node, type NodeProps } from '@xyflow/react';
import type { UmlElement, Selection,ErEntity } from '../contracts';
import {GenericAtlasNode} from './GenericAtlasNode';
import {ErNode} from './ErNode';
import type { Atlas,AtlasTile } from '../atlas/model';
import { umlTitle } from '../atlas/visibility';
import type { LensMark } from '../graph/scope';
import type {TileOverlay} from '../atlas/decorations';
import type {OverlayVisual} from '../embedding/overlays';
import {TileDecoration,StatusDecoration,MemberOverlay} from './TileDecoration';

export type UmlNodeData = Record<string,unknown> & {
  generic?:boolean;genericType?:string;tile:AtlasTile; element:UmlElement|null; expanded:boolean; detail:boolean; effectiveZoom:number;
  color:string; selection:Selection; open:()=>void; selectMember:(id:string)=>void;
  scopeCount?:number|null;contextOnly?:boolean;eligibleElements?:Set<string>;lensMark?:LensMark;lens?:Map<string,LensMark>;
  selectedIds?:Set<string>;testIdPrefix?:string;alwaysShowId?:boolean;
  erEntity?:ErEntity;dataNotation?:'crowFoot'|'uml';
  erAssociationCount?:number;erRegions?:Atlas['erRegions'];
  overlay?:TileOverlay;overlayVisuals?:Map<string,OverlayVisual>;
  statusCounts?:Map<string,number>;statusPalette?:Record<string,string>;statuses?:Map<string,string>;
};
export type UmlCanvasNode = Node<UmlNodeData,'uml'>;

/**
 * @implements REQ-340
 * @implements REQ-382
 * @implements REQ-383
 * @implements REQ-413
 * @implements REQ-414
 * @implements REQ-449
 * @implements REQ-450
 */
export const UmlNode = memo(function UmlNode({data}:NodeProps<UmlCanvasNode>) {
  if(data.generic)return <GenericAtlasNode data={data}/>;
  if(data.erEntity)return <ErNode data={data}/>;
  const {tile,element,expanded,detail,effectiveZoom}=data;
  const scale=tile.bounds.width/tile.unitWidth;
  const selectedId=(id:string|null)=>id!==null&&data.selectedIds?.has(id)||(data.selection?.kind==='element'?data.selection.id===id:data.selection?.kind==='coveragePair'&&(data.selection.sourceId===id||data.selection.targetId===id));
  const selected=selectedId(tile.sourceId);
  const compact=effectiveZoom<.7;
  const title=tile.notation==='bpmnProcess'?'BPMN · Process':tile.notation==='bpmnTask'?'':tile.groupKind==='file'?'«artifact»':tile.groupKind==='directory'?'«spec::directory»':tile.groupKind==='package'?'«package»':tile.viewGroup?'«spec::view»':element?umlTitle(element):'«spec::aspect»';
  const subsystem=element?.stereotype==='subsystem'; // @implements REQ-382 @implements REQ-383
  const safeZoom=Math.max(.00001,effectiveZoom);
  const font=(tile.notation==='bpmnTask'?Math.min(16,Math.max(10,14*safeZoom)):Math.min(18,Math.max(12,15*safeZoom)))/safeZoom;
  const style={'--aspect-color':data.lensMark?.state.color??data.color,'--semantic-zoom':safeZoom,width:tile.unitWidth,height:tile.unitHeight,transform:`scale(${scale})`,transformOrigin:'top left',borderWidth:(expanded?(tile.parent===null?2:1):subsystem?2.5:1.25)/safeZoom,fontSize:font} as React.CSSProperties;
  return <div className={`uml-shell ${expanded?'expanded':''}`} style={{width:tile.bounds.width,height:tile.bounds.height,'--frame-depth':Math.min(tile.depth,4)} as React.CSSProperties}
    data-spec-id={subsystem?(expanded?'REQ-383':'REQ-382'):tile.groupKind==='package'?'REQ-414':'REQ-340'}
    data-depth={tile.depth} data-frame={expanded?(tile.sourceId?'model':'group'):undefined}
    data-testid={data.testIdPrefix?data.testIdPrefix+tile.sourceId:tile.parent===null?`aspect-${tile.aspect}`:tile.sourceId?(tile.primary===false?`occurrence-${tile.id}`:`element-${tile.sourceId}`):`group-${tile.id}`} data-uml-kind={tile.kind}
    data-expanded={String(expanded)} data-notation={tile.notation??'uml'} data-status={tile.status} data-lens-state={data.lensMark?.state.id??'unannotated'} data-context-only={String(data.contextOnly??false)} data-scope-count={data.scopeCount??undefined} data-world-x={tile.bounds.x} data-world-y={tile.bounds.y} data-source-id={tile.sourceId??undefined}>
    <Handle type="target" position={Position.Left} isConnectable={false} style={{opacity:0,pointerEvents:'none'}} />
    <div className={`uml-glyph uml-${tile.kind} ${tile.notation==='bpmnProcess'?'bpmn-process':tile.notation==='bpmnTask'?'bpmn-task':''} ${tile.status==='deprecated'?'deprecated':''} ${expanded?'uml-container':''} ${subsystem?'uml-subsystem':''} ${selected?'member-selected':''}`} style={style}>
      {tile.kind==='component' && <svg className="uml-component-icon" viewBox="0 0 24 24" aria-label="UML component"><path d="M7 3h14v18H7zM3 6h8v4H3zM3 14h8v4H3z" /></svg>}
      {tile.kind==='artifact' && <svg className="uml-artifact-icon" viewBox="0 0 20 24" aria-label="UML artifact"><path d="M2 1h10l6 6v16H2zM12 1v6h6" /></svg>}
      {tile.kind==='node' && <svg className="uml-node-icon" viewBox="0 0 24 24" aria-label="UML deployment node"><path d="M2 7l6-5h14v16l-6 5H2zM2 7h14l6-5M16 7v16" /></svg>}
      <div className="uml-heading" style={{borderBottomWidth:tile.notation==='bpmnTask'?0:1/safeZoom,...(expanded?{padding:`${3/safeZoom}px ${8/safeZoom}px`}:{})}}>
        <div className="uml-stereotype" data-testid={subsystem?`subsystem-keyword-${tile.sourceId}`:undefined} style={{fontSize:Math.min(12,Math.max(9,10*safeZoom))/safeZoom}}>{title || '\u00a0'}</div>
        <div className="uml-name" style={data.alwaysShowId&&effectiveZoom<.45?{maxHeight:'1.3em',whiteSpace:'nowrap',textOverflow:'ellipsis'}:undefined} title={`${tile.filePath??tile.name}${tile.status==='deprecated'?' · Deprecated':''}${data.lensMark?' · '+data.lensMark.state.label:''}`}>{tile.groupKind==='package'&&!tile.name.endsWith('/')?tile.name+'/':tile.name}</div>
        {data.lensMark&&(tile.notation!=='bpmnTask'||effectiveZoom>=.36)&&<span className="lens-badge" title={data.lensMark.annotation.explanation} style={{fontSize:9/safeZoom}}>{data.lensMark.state.label}</span>}
        {data.scopeCount!==null&&data.scopeCount!==undefined&&tile.notation!=='bpmnProcess'&&(tile.children.length>0||!tile.sourceId)&&<span className="slice-count" style={{fontSize:9/safeZoom}}>{data.scopeCount} in slice{data.contextOnly?' · context':''}</span>}
        {tile.codeAvailability==='missing'&&!expanded&&<span className="code-missing">File missing</span>}
        {tile.sourceId && (data.alwaysShowId||!compact||(tile.notation==='bpmnTask'&&effectiveZoom>=(tile.status==='deprecated'?.4:.3))) && <code className="uml-id" style={data.alwaysShowId?{fontSize:9/safeZoom,marginTop:3/safeZoom}:undefined}>{tile.sourceId}</code>}
        {tile.status==='deprecated'&&(tile.notation==='bpmnTask'||effectiveZoom>=.3)&&<span className="bpmn-status">Deprecated</span>}
        {tile.notation==='bpmnProcess'&&expanded&&<div className="bpmn-note" title={tile.diagramNote} data-testid={`process-note-${tile.sourceId}`}>{data.scopeCount!==null&&data.scopeCount!==undefined?`${data.scopeCount} in slice · `:''}{tile.diagramNote}</div>}
        {!tile.sourceId && !expanded && tile.groupKind!=='package' && <div className="uml-count">{tile.count.toLocaleString()} <span>{tile.viewGroup?'referenced elements':'elements'}</span></div>}
        {tile.sourceId && !subsystem && tile.children.length>0 && !expanded && <div className="uml-contained-count">{Math.max(0,tile.count-1)} nested elements</div>}
      </div>
      {!expanded && element && detail && !['action','useCase'].includes(tile.kind) && <>
        {element.properties.length>0 && <div className="uml-compartment uml-properties" aria-label="UML attributes" style={{fontSize:Math.min(15,Math.max(11,12*safeZoom))/safeZoom}}>
          {element.properties.filter(field=>!data.eligibleElements||data.eligibleElements.has(field.sourceElementId)).map(field=><button key={field.id} className={`uml-member nodrag nopan ${selectedId(field.sourceElementId)?'selected':''}`}
            data-testid={`property-${field.sourceElementId}`} data-lens-state={data.lens?.get(field.sourceElementId)?.state.id??'unannotated'} onClick={event=>{event.stopPropagation();data.selectMember(field.sourceElementId);}}>
            <span>{field.name}{field.typeName?`: ${field.typeName}`:''}{field.constraints.length?` {${field.constraints.join(', ')}}`:''}</span>
            {data.lens?.get(field.sourceElementId)&&<small className="lens-field" style={{color:data.lens.get(field.sourceElementId)!.state.color}}> · {data.lens.get(field.sourceElementId)!.state.label}</small>}
            <MemberOverlay visual={data.overlayVisuals?.get(field.sourceElementId)} status={data.statusPalette?data.statuses?.get(field.sourceElementId):undefined} palette={data.statusPalette}/>
          </button>)}
        </div>}
        {element.operations.length>0 && !data.contextOnly && <div className="uml-compartment uml-operations" aria-label="UML operations" style={{fontSize:Math.min(15,Math.max(11,12*safeZoom))/safeZoom}}>
          {element.operations.slice(0,20).map(operation=><div className="uml-operation" key={operation.id}>{operation.name}</div>)}
          {element.operations.length>20 && <div className="uml-operation">… {element.operations.length-20} more operations</div>}
        </div>}
      </>}
      {!expanded && (tile.children.length>0 || !tile.sourceId || (element?.properties.length??0)>0 || subsystem) && (()=>{
        const link=<button className="uml-open nodrag nopan" aria-label={`Open ${tile.sourceId??tile.name}`} onClick={event=>{event.stopPropagation();data.open();}}>{tile.sourceId?'Explore detail':'Explore package'} ↗</button>;
        if(tile.groupKind==='package')return <div className="uml-footer uml-package-footer" data-testid={`package-children-${tile.id}`} title={`${tile.count} nested elements`}>{link}<span className="uml-package-count">{tile.count} {tile.count===1?'element':'elements'}</span></div>;
        if(!subsystem||!tile.sourceId)return link;
        const label=`${Math.max(0,tile.count-1)} nested elements`;
        return <div className="uml-footer" style={{fontSize:12/safeZoom}} data-testid={`subsystem-footer-${tile.sourceId}`}>
          {compact?null:link}
          <button className="uml-chip nodrag nopan" title={label} aria-label={label} data-testid={`subsystem-children-${tile.sourceId}`} onClick={event=>{event.stopPropagation();data.open();}}>
            <svg viewBox="0 0 24 24" width="1em" height="1em" aria-hidden="true"><path d="M12 3l9 5-9 5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5" fill="none" stroke="currentColor" strokeWidth="2"/></svg>
            <span>{Math.max(0,tile.count-1)}</span>
          </button>
        </div>;
      })()}
    </div>
    {expanded&&data.erRegions?.map(region=>{
      const eligible=region.entityIds.filter(id=>!data.eligibleElements||data.eligibleElements.has(id));
      if(!eligible.length||region.bounds.width*effectiveZoom/scale<140)return null;
      const cameraZoom=effectiveZoom/scale;
      return <svg key={region.id} className={'er-region er-region-'+region.id} data-testid={'er-region-'+region.id} width={region.bounds.width} height={region.bounds.height} style={{left:region.bounds.x-tile.bounds.x,top:region.bounds.y-tile.bounds.y}}>
        {region.id==='unassociated'&&<rect width="100%" height="100%" fill="none" stroke={hostColor('#b9cdc1','stroke')} strokeWidth={1/cameraZoom} strokeDasharray={`${4/cameraZoom} ${4/cameraZoom}`}/>}
        <text x="0" y={-6/cameraZoom} fontSize={10/cameraZoom} fill={hostColor('#668272','fill')}>{region.id==='connected'?'Declared data associations':'No declared data associations'} · {eligible.length} entities</text>
      </svg>;
    })}
    <StatusDecoration data={data}/><TileDecoration data={data}/><Handle type="source" position={Position.Right} isConnectable={false} style={{opacity:0,pointerEvents:'none'}} />
  </div>;
});
