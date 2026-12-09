import type { BpmnProcess } from '../contracts';
import { layoutPositions } from '../layout/dagre';

// Called by the atlas worker once per capture, never by a zoom/selection frame.
export function layoutProcess(process:BpmnProcess) {
  const width=360,height=150;
  const layout=layoutPositions({jobId:0,direction:'TB',rankSep:110,nodeSep:100,nodes:process.tasks.map(t=>({id:t.id,width,height})),
    edges:process.flows.map(f=>({id:f.sourceRecordId,source:f.source,target:f.target}))});
  return {positions:layout.positions,taskWidth:width,taskHeight:height,
    width:Math.max(width,...Object.values(layout.positions).map(p=>p.x+width))+75,
    height:Math.max(height,...Object.values(layout.positions).map(p=>p.y+height))+250};
}
