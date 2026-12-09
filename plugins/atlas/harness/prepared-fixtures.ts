import investigation from '../fixtures/prepared-views/scenario-investigation.json';
import context from '../fixtures/prepared-views/scenario-context.json';
import type {PreparedCatalog,PreparedView,Snapshot} from '../src/contracts';

/** Bind illustrative templates to the frozen real capture, as the standalone fixture port does. */
export function preparedFixtures(snapshot:Snapshot):PreparedCatalog {
  return {schemaVersion:1,projectId:snapshot.sourcePath,projectName:snapshot.projectName,sourceRevision:snapshot.revision,
    fixtures:[investigation,context].map(template=>{
      const view=structuredClone(template) as unknown as PreparedView;
      view.projectId=snapshot.sourcePath;view.sourceRevision=snapshot.revision;
      const members=new Set(view.scope.elementIds);
      view.scope.relationshipIds=snapshot.relationships.filter(record=>members.has(record.source)&&members.has(record.target)).map(record=>record.id);
      for(const path of view.traces?.paths??[])path.relationshipIds=path.relationshipIds.map(id=>{
        const reference=id.startsWith('$RECORD:')?id.slice('$RECORD:'.length):null;
        const matches=reference?snapshot.relationships.filter(record=>record.sourceRef===reference):[];
        return matches.length===1?matches[0].id:id;
      });
      return {id:view.id,title:view.title,validation:{view,diagnostics:[]}};
    })};
}
