import {useEffect,useRef,useState} from 'react';
import type {PreparedCatalog,PreparedRequestContext,PreparedView} from '../contracts';
import {useKnowledgeSource} from '../sources/source-context';

export function downloadPrepared(view:PreparedView){
  downloadJson(view,'prepared-view.json');
}
export function downloadJson(value:unknown,filename:string){
  const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));
  const link=document.createElement('a');link.href=url;link.download=filename;link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

export function PreparedViewLoader({apply,close,context}:{apply:(view:PreparedView)=>void;close:()=>void;context:PreparedRequestContext}){
  const dialog=useRef<HTMLDialogElement>(null);
  const importPanel=useRef<HTMLDetailsElement>(null);
  const active=useRef({generation:0,controller:new AbortController()});
  const source=useKnowledgeSource();
  const [catalog,setCatalog]=useState<PreparedCatalog|null>(null),[error,setError]=useState('');
  const [json,setJson]=useState(''),[busy,setBusy]=useState(false);
  const dismiss=()=>{active.current.controller.abort();active.current.generation++;close();};
  useEffect(()=>{
    const controller=new AbortController();dialog.current?.showModal();
    source.prepared(controller.signal).then(setCatalog).catch(error=>{if(!controller.signal.aborted)setError(String(error));});
    return()=>{controller.abort();active.current.controller.abort();active.current.generation++;dialog.current?.close();};
  },[source]);
  const load=async(value:unknown)=>{
    active.current.controller.abort();const generation=active.current.generation+1,controller=new AbortController();
    active.current={generation,controller};setBusy(true);setError('');
    try{
      const result=await source.validatePrepared(value,controller.signal);
      if(controller.signal.aborted||active.current.generation!==generation)return;
      if(result.view){
        if(result.view.projectId!==context.projectId||result.view.sourceRevision!==context.sourceRevision)throw new Error('The host capture changed since this map opened. Reload to use the new capture.');
        apply(result.view);dismiss();
      }
      else setError(result.diagnostics.map(d=>`${d.sourcePath}: ${d.message}`).join('\n'));
    }catch(error){if(!controller.signal.aborted&&active.current.generation===generation)setError(String(error));}
    finally{if(!controller.signal.aborted&&active.current.generation===generation)setBusy(false);}
  };
  const parse=()=>{try{void load(JSON.parse(json));}catch(error){active.current.controller.abort();active.current.generation++;setBusy(false);setError('Invalid JSON: '+String(error));}};
  return <dialog className="prepared-loader" aria-labelledby="prepared-loader-title" ref={dialog} onCancel={event=>{event.preventDefault();dismiss();}}>
    <header><div><h2 id="prepared-loader-title">Prepared views</h2><p>Load a supplied slice and annotations into the existing map.</p></div><button className="panel-close" aria-label="Close prepared views" onClick={dismiss}>×</button></header>
    <section aria-label="Local prepared fixtures"><h3>Local examples</h3><p>Fixtures use real element IDs. Their review labels and findings are illustrative demo data.</p>
      {!catalog&&!error&&<p>Loading examples…</p>}
      {catalog?.fixtures.map(fixture=><article key={fixture.id}><strong>{fixture.title}</strong>{fixture.validation.view?<><p>{fixture.validation.view.summary}</p><div className="prepared-actions"><button onClick={()=>void load(fixture.validation.view)} aria-label={`Load ${fixture.title}`}>Load view</button><button onClick={()=>{setJson(JSON.stringify(fixture.validation.view,null,2));setError('');if(importPanel.current)importPanel.current.open=true;}}>Inspect JSON</button><button onClick={()=>downloadPrepared(fixture.validation.view!)}>Download JSON</button></div></>:<p>{fixture.validation.diagnostics.map(d=>d.message).join(' · ')}</p>}</article>)}
    </section>
    <details ref={importPanel}><summary>Import prepared JSON</summary><p>The document must match this project and captured revision.</p>
      <details><summary>Producer context</summary><pre>{JSON.stringify(context,null,2)}</pre><button onClick={()=>downloadJson(context,'prepared-context.json')}>Download request context</button></details>
      <label>Choose JSON file<input aria-label="Choose prepared view JSON file" type="file" accept="application/json,.json" onChange={async event=>{
        const file=event.target.files?.[0];if(!file)return;
        active.current.controller.abort();const generation=++active.current.generation;setBusy(false);setError('');
        try{const value=await file.text();if(generation===active.current.generation)setJson(value);}catch(error){if(generation===active.current.generation)setError(String(error));}
      }}/></label>
      <textarea aria-label="Prepared view JSON" value={json} onChange={event=>setJson(event.target.value)} spellCheck={false}/>
      <button onClick={parse} disabled={!json.trim()}>Validate and load JSON</button>
    </details>
    {busy&&<p className="loading-state" style={{padding:40}} role="status">Validating prepared view…</p>}{error&&<pre className="prepared-error" role="alert">{error}</pre>}
    <footer><button onClick={dismiss}>Cancel</button><span>No source files are changed.</span></footer>
  </dialog>;
}
