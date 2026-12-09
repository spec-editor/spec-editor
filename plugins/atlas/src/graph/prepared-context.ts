import type {Frame,PreparedRequestContext,Snapshot} from '../contracts';
import {selectionReferences} from './investigations';

export function preparedContext(snapshot:Pick<Snapshot,'sourcePath'|'revision'>,frame:Frame):PreparedRequestContext {
  const selected=frame.selection;
  const references=selectionReferences(selected,frame.preparedView);
  return {schemaVersion:1,projectId:snapshot.sourcePath,sourceRevision:snapshot.revision,viewId:frame.preparedView?.id??null,
    selectedElementIds:references.elementIds,selectedRelationshipIds:references.relationshipIds,selectedTraceIds:references.traceIds,selectedWorkItemIds:references.workItemIds,
    selectedTraceHop:selected?.kind==='trace'?selected.hop:null,
    selectedMappingIds:selected?.kind==='coveragePair'?selected.mappingIds:[],representation:frame.representation,dataNotation:frame.dataNotation??'crowFoot',lensId:frame.lensId,
    scope:frame.scope.kind==='prepared'&&frame.preparedView?{kind:'prepared',definition:frame.preparedView.scope}:{kind:'project'}};
}
