import fixture from '../../../crates/viz-core/fixtures/bpmn-branches.snapshot.json';
import type {HostSnapshot} from '../src/contracts';
export function scenarioFixture(packet:HostSnapshot,mode:string|null,cardinality:string|null){
  if(mode){const sample=fixture as unknown as HostSnapshot;packet.snapshot.elements.push(...structuredClone(sample.snapshot.elements));packet.elements.push(...structuredClone(sample.elements));
    packet.snapshot.relationships.push(...structuredClone(sample.snapshot.relationships.filter(r=>mode!=='authoring'||!['branch-alt','branch-parallel','join-alt'].includes(r.id))));
    const aspect=packet.snapshot.aspects.find(a=>a.id==='user_scenarios');if(aspect)aspect.elementCount+=sample.snapshot.elements.length;
    packet.snapshot.revision+=':scenario-fixture-'+mode;
  }
  if(cardinality){const m=packet.snapshot.methodology as unknown as {aspects:{element_types:{relationship_types?:{name:string;cardinality:string}[]}[];relationship_types?:{name:string;cardinality:string}[]}[];relationship_types?:{name:string;cardinality:string}[]};
    const declarations=[...m.aspects.flatMap(a=>[...(a.relationship_types??[]),...a.element_types.flatMap(t=>t.relationship_types??[])]),...(m.relationship_types??[])];
    for(const r of declarations)if(r.name==='next_step')r.cardinality=cardinality;
  }
}
