import {Handle,Position} from '@xyflow/react';
import type {UmlNodeData} from './UmlNode';
import {TileDecoration,StatusDecoration,MemberOverlay} from './TileDecoration';

export function ErNode({data}:{data:UmlNodeData}){
  const {tile,detail,effectiveZoom,erEntity:entity}=data;if(!entity)return null;
  const zoom=Math.max(.00001,effectiveZoom),scale=tile.bounds.width/tile.unitWidth;
  const selected=(id:string)=>data.selectedIds?.has(id)||(data.selection?.kind==='element'&&data.selection.id===id);
  const fields=entity.fields.filter(f=>!data.eligibleElements||data.eligibleElements.has(f.id));
  const notation=data.dataNotation??'crowFoot';
  return <div className="uml-shell er-shell" style={{width:tile.bounds.width,height:tile.bounds.height}} data-testid={'element-'+entity.id} data-uml-kind="class" data-notation="erEntity" data-data-notation={notation}
    data-expanded="false" data-status={entity.status} data-source-id={entity.id} data-association-count={data.erAssociationCount} data-context-only={String(data.contextOnly??false)} data-lens-state={data.lensMark?.state.id??'unannotated'} data-world-x={tile.bounds.x} data-world-y={tile.bounds.y}>
    <Handle type="target" position={Position.Left} isConnectable={false} style={{opacity:0,pointerEvents:'none'}}/>
    <div className={'er-glyph '+(selected(entity.id)?'er-selected ':'')+(data.contextOnly?'er-context':'')} style={{width:tile.unitWidth,height:tile.unitHeight,transform:`scale(${scale})`,transformOrigin:'top left',borderWidth:1.25/zoom,fontSize:Math.min(15,Math.max(12,14*zoom))/zoom,'--aspect-color':data.lensMark?.state.color??data.color} as React.CSSProperties}>
      <header className={'er-heading '+(!detail?'er-compact':'')} style={!detail?{height:Math.min(tile.unitHeight,36/zoom),padding:`${3/zoom}px ${5/zoom}px`}:undefined}>{detail&&<small style={{fontSize:9/zoom}}>{notation==='uml'?'«entity» · UML class':'ENTITY'}{data.erAssociationCount===0?' · no data associations':''}</small>}<div className="uml-name" title={entity.name} style={!detail?{whiteSpace:'nowrap',maxHeight:'1.3em',paddingRight:14/zoom,margin:'0 0 2px'}:undefined}>{entity.name}</div><code style={{fontSize:9/zoom}}>{entity.id}</code>{entity.tableName&&detail&&<span className="er-table">table: {entity.tableName}</span>}{entity.status==='deprecated'&&<span className="er-deprecated">Deprecated</span>}
      {data.lensMark&&<span className="lens-badge" style={{fontSize:9/zoom}} title={data.lensMark.annotation.explanation}>{data.lensMark.state.label}</span>}</header>
      {detail?<div className="er-fields" aria-label={notation==='uml'?'UML attributes':'ER attributes'} style={{fontSize:Math.min(14,Math.max(10,12*zoom))/zoom}}>
        {fields.map(field=><button className={'er-field uml-member nodrag nopan '+(selected(field.id)?'selected ':'')+(field.status==='deprecated'?'er-deprecated':'')} key={field.id} data-testid={'property-'+field.id} data-field-id={field.id} data-data-type={field.dataType??'unspecified'} data-primary-key={String(field.primaryKey===true)} data-foreign-key={String(field.foreignKey===true)} data-status={field.status} data-lens-state={data.lens?.get(field.id)?.state.id??'unannotated'}
          title={`${field.id} · ${field.name} · type ${field.dataType??'not declared'}${field.required===null?'':field.required?' · required':' · optional'}${field.unique?' · unique':''}${field.status==='deprecated'?' · Deprecated':''}`}
          onClick={event=>{event.stopPropagation();data.selectMember(field.id);}}>
          <span className="er-key">{field.primaryKey?'PK':field.foreignKey?'FK':field.unique?'UQ':''}{field.primaryKey&&field.foreignKey?' FK':''}</span>
          <span className="er-field-name">{field.name}{notation==='uml'&&field.dataType?` : ${field.dataType}`:''}{field.status==='deprecated'&&<small> Deprecated</small>}</span>
          {(notation==='crowFoot'||!field.dataType)&&<span className={'er-type '+(!field.dataType?'er-unspecified':'')}>{field.dataType??'?'}</span>}
          {field.required!==null&&<span className="er-required" title={field.required?'Required field':'Optional field'}>{field.required?'!':'○'}</span>}
          {data.lens?.get(field.id)&&<small className="lens-field" style={{color:data.lens.get(field.id)!.state.color}}>{data.lens.get(field.id)!.state.label}</small>}
          <MemberOverlay visual={data.overlayVisuals?.get(field.id)} status={data.statusPalette?data.statuses?.get(field.id):undefined} palette={data.statusPalette}/>
        </button>)}
        {!fields.length&&<p className="er-empty">{entity.fields.length?'Fields outside this slice':'No fields declared'}</p>}
      </div>:tile.unitHeight*zoom>=60&&<div className="er-field-count" style={{fontSize:9/zoom,padding:`${3/zoom}px ${5/zoom}px`}}>{fields.length} {fields.length===1?'attribute':'attributes'}</div>}
      <button className={(detail?'uml-open':'er-open-compact')+' nodrag nopan'} style={!detail?{right:3/zoom,top:3/zoom,fontSize:12/zoom}:undefined} aria-label={'Open '+entity.id} onClick={event=>{event.stopPropagation();data.open();}}>{detail?'Explore entity ↗':'↗'}</button>
    </div>
    <StatusDecoration data={data}/><TileDecoration data={data}/><Handle type="source" position={Position.Right} isConnectable={false} style={{opacity:0,pointerEvents:'none'}}/>
  </div>;
}
