import type {ErDocument} from '../contracts';
export function ErToolbar({document,notation,change,routeFailures=0,hiddenLabels=0}:{document:ErDocument;notation:'crowFoot'|'uml';change:(value:'crowFoot'|'uml')=>void;routeFailures?:number;hiddenLabels?:number}){
  const unknownTypes=document.entities.reduce((n,e)=>n+e.fields.filter(f=>!f.dataType).length,0);
  const unknownCardinality=document.relationships.filter(r=>r.kind==='association'&&(!r.sourceMultiplicity||!r.targetMultiplicity)).length;
  const connected=new Set(document.relationships.flatMap(r=>[r.source,r.target])),unassociated=document.entities.filter(e=>!connected.has(e.id)).length;
  return <section className="er-toolbar" aria-label="Data model controls" data-testid="er-toolbar" onWheel={event=>event.stopPropagation()} onPointerDown={event=>event.stopPropagation()}>
    <label>Data model <select aria-label="Data model notation" value={notation} onChange={event=>change(event.target.value as 'crowFoot'|'uml')}><option value="crowFoot">ER · Crow’s Foot</option><option value="uml">UML data model</option></select></label>
    <details><summary>Notation &amp; source limits</summary><div><strong>Logical data model</strong><p>{document.entities.length} entities · {document.relationships.length} data relationship records. Canonical fields remain selectable.</p>
      <p>{unassociated} entities have no declared data associations. They occupy a labeled area; select an entity for its cross-aspect knowledge links. Their isolation in ER does not mean they have no knowledge-graph links.</p>
      <p>{unknownTypes} field types and {unknownCardinality} association multiplicity pairs are not declared in this capture. “?” means unspecified, never zero.</p>
      <p>Crow’s Foot: ○| zero or one; || exactly one; ○&lt; zero or many; |&lt; one or many. Other declared intervals use their exact text.</p>
      <p>UML: solid association; open arrow only for declared navigability; × explicitly non-navigable; hollow/filled diamond only for declared aggregation/composition; hollow triangle toward the general classifier; dashed arrow for a dependency. Missing multiplicities are omitted.</p>
      <p>PK/FK/UQ and required/optional field flags appear only when declared. Knowledge-link cardinality is separate from domain multiplicity. No foreign keys or composition lifetime are inferred.</p>
      <p>{document.omittedRecords.length} intra-data records describe field membership or knowledge references; inspect them through each element’s complete Connections list. Cross-aspect links remain there too.</p>
      <p>Associations use a constraint-based layout with separate routing lanes. Diagram windows show at most 240 data-link bundles. Routing caches at most 240 distinct routes with up to 48 nearby obstacles per route; identical parallel records share geometry. The footer discloses shown/eligible bundles; the complete Connections list retains every record.</p>
      {hiddenLabels>0&&<p>{hiddenLabels} crowded labels are deferred until zoom makes room. Select their connector paths or use Connections to inspect the exact types.</p>}
      {routeFailures>0&&<p>{routeFailures} routes use a fallback path; obstacle-free routing was not available. Exact records remain inspectable.</p>}
      {document.diagnostics.map((d,i)=><p key={i}>{d.message}</p>)}</div></details>
  </section>;
}
