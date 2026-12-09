import {defaultVoiceLocale,matchPhrase,normalizeUtterance,voiceLocale} from './locales';
import type {Frame,PreparedRequestContext,Representation,Snapshot,VoicePreparedRequest} from '../contracts';

export type Command = {kind:'back'|'close'|'summary'|'stop'} | {kind:'scope';value:'project'|'prepared'}
  | {kind:'element'|'aspect';id:string} | {kind:'representation';value:Representation}
  | {kind:'hop';offset:1|-1} | {kind:'demo';id:'scenario-investigation'|'coverage-sample'}
  | {kind:'links'|'code'} | {kind:'lens';id:string|null};
export type Interpretation = {kind:'command';command:Command} | {kind:'choices';message:string;choices:{label:string;command:Command}[]}
  | {kind:'request';message:string} | {kind:'notice';message:string};
export function contextKey(context:PreparedRequestContext){return JSON.stringify(context);}
export function canonicalSpokenId(text:string,language=defaultVoiceLocale.id):string|null {
  const words=voiceLocale(language).numberWords;
  const expanded=text.toLowerCase().split(/\s+/).map(w=>words[w]??w).join(' ');
  const match=expanded.match(/^([a-z]{2,5})[\s-]*((?:\d[\s-]*){1,6})$/i);
  return match?`${match[1].toUpperCase()}-${match[2].replace(/\D/g,'').padStart(3,'0')}`:null;
}
export function interpret(utterance:string,snapshot:Snapshot,frame:Frame,language=defaultVoiceLocale.id):Interpretation {
  const text=normalizeUtterance(utterance),locale=voiceLocale(language);
  const command=(command:Command):Interpretation=>({kind:'command',command});
  for(const kind of ['back','close','summary','stop'] as const)if(matchPhrase(locale,kind,text))return command({kind});
  const scope=matchPhrase(locale,'scope',text)?.phrase.value;
  if(scope==='project')return command({kind:'scope',value:scope});
  if(scope==='prepared')return frame.preparedView?command({kind:'scope',value:scope}):{kind:'notice',message:'No prepared slice is loaded.'};
  const hop=matchPhrase(locale,'hop',text)?.phrase.offset;if(hop)return command({kind:'hop',offset:hop});
  for(const kind of ['links','code'] as const)if(matchPhrase(locale,kind,text))return command({kind});
  const demo=matchPhrase(locale,'demo',text)?.phrase.id;
  if(demo==='scenario-investigation'||demo==='coverage-sample')return command({kind:'demo',id:demo});
  const lensPhrase=matchPhrase(locale,'lens',text);
  if(lensPhrase){
    if(lensPhrase.phrase.value!=='capture')return command({kind:'lens',id:null});
    const title=lensPhrase.match[1],lens=frame.preparedView?.lenses.find(l=>l.title.toLowerCase()===title||l.id.toLowerCase()===title);
    if(lens)return command({kind:'lens',id:lens.id});
  }
  const representation=matchPhrase(locale,'representation',text)?.phrase.value as Representation|undefined;
  if(representation){
    const supported=representation==='map'||(representation==='coverage'?frame.preparedView?.coverage:representation==='traces'?frame.preparedView?.traces:frame.preparedView?.work);
    return supported?command({kind:'representation',value:representation}):{kind:'request',message:`${representation} needs a prepared answer for this context. Export the request for your analytics provider, or explicitly load a demo.`};
  }
  const elementQuery=matchPhrase(locale,'element',text)?.match[1];
  // Complex questions containing an ID retain their complete producer meaning.
  const id=elementQuery?canonicalSpokenId(elementQuery,language):null;
  if(id){
    if(snapshot.elements.some(e=>e.id===id))return command({kind:'element',id});
    return {kind:'notice',message:`${id} is not in the captured project.`};
  }
  const aspectPhrase=matchPhrase(locale,'aspect',text);
  const aspects=snapshot.aspects.filter(a=>aspectPhrase?.phrase.id?a.id===aspectPhrase.phrase.id:a.title.toLowerCase()===aspectPhrase?.match[1]||a.id.toLowerCase()===aspectPhrase?.match[1]);
  if(aspects.length===1)return command({kind:'aspect',id:aspects[0].id});
  const matches=snapshot.elements.filter(e=>e.title.toLowerCase()===elementQuery);
  if(matches.length===1)return command({kind:'element',id:matches[0].id});
  if(matches.length>1)return {kind:'choices',message:`Which element did you mean? ${matches.length>8?`${matches.length} matches; showing the first eight. Type a canonical ID for another match.`:''}`,choices:matches.slice(0,8).map(e=>({label:`${e.id} · ${e.title}`,command:{kind:'element',id:e.id}}))};
  return {kind:'request',message:'This needs a prepared answer. The request preserves your selection, scope, lens, and revision; no analytics provider is connected yet.'};
}
export function producerRequest(utterance:string,language:string,context:PreparedRequestContext,previousTurnId:string|null):VoicePreparedRequest {
  return {schemaVersion:1,requestId:crypto.randomUUID(),utterance,language,context,previousTurnId};
}

export function summarize(snapshot:Snapshot,frame:Frame):string {
  const view=frame.preparedView,selected=frame.selection;
  const prefix=view?.producer.kind==='fixture'?'Illustrative demo. ':'';
  const scope=frame.scope.kind==='prepared'?`Scope: ${view?.scope.label??'prepared slice'}. `:'Scope: whole project. ';
  if(['work','priority','gaps'].includes(frame.representation)&&view?.work&&selected?.kind!=='workItem'){
    const work=view.work,items=frame.representation==='gaps'?work.items.filter(i=>i.kind==='gap'):work.items;
    const first=frame.representation==='priority'?work.items.find(i=>i.id===work.priorityOrder[0]):null;
    return prefix+scope+`${items.length} supplied ${frame.representation==='gaps'?'gap findings':frame.representation==='priority'?'prioritized work items':'work items across '+work.lanes.length+' declared lanes'}. ${first?`First in producer order: ${first.title}; evidence ${first.evidenceState}. `:''}Work states and priority order come from the prepared answer.`;
  }
  if(frame.representation==='coverage'&&view?.coverage&&selected?.kind!=='coveragePair'){
    const assessment=selected?.kind==='element'?view.coverage.assessments.find(a=>a.elementId===selected.id):null;
    if(assessment)return prefix+scope+`${assessment.elementId}: supplied ${assessment.status} assessment; evidence ${assessment.evidenceState}. ${assessment.explanation}`;
    return prefix+scope+`${view.coverage.title}: ${view.coverage.source.elementIds.length} eligible source elements, ${view.coverage.target.elementIds.length} targets, ${view.coverage.mappings.length} supplied mappings. Coverage and evidence freshness are separate.`;
  }
  if(selected?.kind==='trace'){
    const path=view?.traces?.paths.find(p=>p.id===selected.pathId);
    if(path){const hop=selected.hop,r=hop!==null?snapshot.relationships.find(r=>r.id===path.relationshipIds[hop]):null;
      return prefix+scope+(r?`Hop ${(hop??0)+1}: ${r.source} ${r.relationshipType} ${r.target}; walk ${path.elementIds[hop!]} to ${path.elementIds[hop!+1]}. `:`${path.title}: ${path.relationshipIds.length} relationship records. `)+`Producer trace: ${path.completeness}; evidence ${path.evidenceState}. Trace completeness does not establish implementation coverage.`;}
  }
  if(selected?.kind==='workItem'){
    const item=view?.work?.items.find(i=>i.id===selected.id),rank=view?.work?.priorityOrder.indexOf(selected.id)??-1;
    if(item)return prefix+scope+`${item.title}. ${item.kind} in ${view?.work?.lanes.find(l=>l.id===item.laneId)?.title??item.laneId}; ${rank>=0?`producer priority ${rank+1}; `:''}evidence ${item.evidenceState}${item.blockedBy.length?`; ${item.blockedBy.length} declared blockers`:''}.`;
  }
  if(selected?.kind==='coveragePair'){
    const assessment=view?.coverage?.assessments.find(a=>a.elementId===selected.sourceId);
    return prefix+scope+`${selected.sourceId} to ${selected.targetId}: ${selected.mappingIds.length} supplied mappings. Source assessment: ${assessment?.status??'not supplied'}; evidence ${assessment?.evidenceState??'unloaded'}.`;
  }
  if(selected?.kind==='element'){
    const e=snapshot.elements.find(e=>e.id===selected.id);
    if(e){const links=snapshot.relationships.filter(r=>r.source===e.id||r.target===e.id);return prefix+scope+`${e.id}, ${e.title}. ${e.elementType}; lifecycle ${e.status||'unspecified'}; ${links.length} incoming and outgoing records, including ${links.filter(r=>r.unresolved).length} unresolved targets. Links alone do not establish coverage.`;}
  }
  if(selected?.kind==='aspect'){const a=snapshot.aspects.find(a=>a.id===selected.id);if(a)return scope+`${a.title}, ${a.elementCount} elements in the captured project. The current scope and lens still apply.`;}
  if(view?.narration)return prefix+scope+view.narration.summary;
  return prefix+scope+(view?`${view.title}. ${view.summary}`:`${snapshot.aspects.length} methodology aspects, ${snapshot.elements.length} elements and ${snapshot.relationships.length} relationship records. Select an aspect or ask to open an element.`);
}
export function shortSpeech(text:string){return text.split(/\s+/).slice(0,75).join(' ');}
