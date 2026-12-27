/** @implements REQ-182 -- mic button is disabled with a tooltip when no speech provider is available */
import {flushSync} from 'react-dom';
import {useCallback,useId,useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import type {Frame,PreparedRequestContext,PreparedView,Representation,Selection,Snapshot,SpeechStatus,VoicePreparedRequest} from '../contracts';
import {useKnowledgeSource} from '../sources/source-context';
import {contextKey,interpret,producerRequest,shortSpeech,summarize,type Command} from '../voice/commands';
import {localOutput,recordPcm,type Recording} from '../voice/providers';
import {startWebSpeechRecognition,webSpeechAvailable,type WebSpeechSession} from '../voice/web-speech';
import {defaultVoiceLocale,followUpIndex,voiceLocales} from '../voice/locales';
import '../voice.css';

type Choice={label:string;command?:Command;utterance?:string};
type Turn={id:string;utterance:string;reply:string;anchor:string;choices:Choice[];request?:VoicePreparedRequest};
export interface VoiceActions {
  discuss?(elementId:string|null):void;
  back():void;close():void;scope(kind:'project'|'prepared'):void;reveal(id:string):void;aspect(id:string):void;
  representation(kind:Representation):void;lens(id:string|null):void;
  investigate(kind:Representation,selection:Selection):void;links(ids:string[]):void;prepare(view:PreparedView):void;
}
type Phase='idle'|'permission'|'recording'|'transcribing'|'executing';
/** @implements REQ-175 @implements REQ-176 @implements REQ-205: compact controls leave the idle search hint its own in-flow line in the Atlas host toolbar. */
export function VoicePanel({snapshot,frame,context,actions,disabled,input,onInput,searchResults}:{snapshot:Snapshot;frame:Frame;context:PreparedRequestContext;actions:VoiceActions;disabled:boolean;input:string;onInput:(value:string)=>void;searchResults?:ReactNode}) {
  const source=useKnowledgeSource(),speech=source.speech,inputId=useId();
  const setInput=onInput;
  const [suggestions,setSuggestions]=useState(false);
  const [forceAsk,setForceAsk]=useState(false),[highlighted,setHighlighted]=useState(0),[contextRemoved,setContextRemoved]=useState(false);
  const [micPermission,setMicPermission]=useState<PermissionState|null>(null);
  const selectedId=frame.selection?.kind==='element'?frame.selection.id:null;
  const askedElement=contextRemoved?null:selectedId;
  const question=/^\s*\?|[?？]|^\s*(why|what|how|which|where|when|who|can|could|does|do|is|are|should|\u043f\u043e\u0447\u0435\u043c\u0443|\u043a\u0430\u043a|\u0447\u0442\u043e|\u043a\u0430\u043a\u043e\u0439|\u0437\u0430\u0447\u0435\u043c)\b/i.test(input)||input.trim().split(/\s+/).length>4;
  const hasMatches=snapshot.elements.some(element=>(element.id+' '+element.title).toLowerCase().includes(input.trim().toLowerCase()));
  const askVisible=!!source.discuss&&!!input.trim()&&(forceAsk||question||!hasMatches);
  useEffect(()=>{setContextRemoved(false);},[selectedId]);
  useEffect(()=>{
    let current=true,permission:PermissionStatus|undefined;
    navigator.permissions?.query({name:'microphone' as PermissionName}).then(value=>{permission=value;const update=()=>{if(current)setMicPermission(value.state);};value.onchange=update;update();}).catch(()=>{});
    return()=>{current=false;if(permission)permission.onchange=null;};
  },[]);
  const searchForm=useRef<HTMLFormElement>(null),suggestionPanel=useRef<HTMLDivElement>(null),suggestionId=useId();
  const showSuggestions=suggestions&&!!input.trim()&&!disabled;
  // @implements REQ-193 — the host toolbar scrolls and clips descendants;
  // a top-layer popover keeps the suggestions visible and clickable.
  useLayoutEffect(()=>{
    const panel=suggestionPanel.current,form=searchForm.current;
    if(!showSuggestions||!panel||!form)return;
    const position=()=>{
      const box=form.getBoundingClientRect(),gap=4,margin=8;
      const width=Math.min(Math.max(box.width,320),window.innerWidth-margin*2);
      panel.style.left=`${Math.max(margin,Math.min(box.left,window.innerWidth-width-margin))}px`;
      panel.style.top=`${box.bottom+gap}px`;
      panel.style.width=`${width}px`;
      panel.style.maxHeight=`${Math.max(0,Math.min(400,window.innerHeight-box.bottom-gap-margin))}px`;
    };
    position();if(!panel.matches(':popover-open'))panel.showPopover();
    window.addEventListener('resize',position);window.addEventListener('scroll',position,true);
    return()=>{try{if(panel.matches(':popover-open'))panel.hidePopover();}catch{/* panel already detached */}window.removeEventListener('resize',position);window.removeEventListener('scroll',position,true);};
  },[showSuggestions,input]);
  useLayoutEffect(()=>{suggestionPanel.current?.querySelectorAll('button').forEach((button,index)=>{button.dataset.highlighted=String(index===highlighted);});},[highlighted,showSuggestions,input,askVisible]);
  const [language,setLanguage]=useState(defaultVoiceLocale.id),[mode,setMode]=useState('local');
  const demo=input;
  const [expanded,setExpanded]=useState(false),[speakReplies,setSpeakReplies]=useState(false);
  const [phase,setPhase]=useState<Phase>('idle'),[status,setStatus]=useState<SpeechStatus|null>(null),[statusError,setStatusError]=useState('');
  const [message,setMessage]=useState(''),[turns,setTurns]=useState<Turn[]>([]),[speaking,setSpeaking]=useState(false);
  const [outputError,setOutputError]=useState('');
  const generation=useRef(0),controller=useRef<AbortController|null>(null),recording=useRef<Recording|null>(null),webSpeech=useRef<WebSpeechSession|null>(null),phaseRef=useRef<Phase>('idle');
  const doc=useRef({value:frame.preparedView,version:0});if(doc.current.value!==frame.preparedView)doc.current={value:frame.preparedView,version:doc.current.version+1};
  const key=useMemo(()=>contextKey(context)+`|doc:${doc.current.version}`,[context,doc.current.version]);
  const paidRequired=Boolean((status as {paidRequired?:boolean;paid_required?:boolean}|null)?.paidRequired||(status as {paid_required?:boolean}|null)?.paid_required);
  const browserSpeechFallback=!paidRequired&&!status?.ready&&typeof webSpeechAvailable==='function'&&webSpeechAvailable();
  const speechReady=!paidRequired&&(status?.ready===true||browserSpeechFallback);
  const live=useRef({frame,context,key,actions,language,mode,demo,speakReplies,disabled,speechReady,browserSpeechFallback,paidRequired});live.current={frame,context,key,actions,language,mode,demo,speakReplies,disabled,speechReady,browserSpeechFallback,paidRequired};
  const anchor=useRef(key),lastTurn=turns.at(-1);
  const committing=useRef(false);
  const setState=(next:Phase)=>{phaseRef.current=next;setPhase(next);};
  const stopOutput=useCallback(()=>{localOutput.stop();setSpeaking(false);setOutputError('');},[]);
  const cancel=useCallback((reason='Cancelled.')=>{
    committing.current=false;
    generation.current++;controller.current?.abort();controller.current=null;recording.current?.cancel();recording.current=null;webSpeech.current?.cancel();webSpeech.current=null;
    phaseRef.current='idle';setPhase('idle');localOutput.stop();setSpeaking(false);setOutputError('');setMessage(reason);
  },[]);
  const refresh=useCallback(()=>{const abort=new AbortController();(speech?.status(abort.signal)??Promise.resolve({engine:'No speech provider configured',ready:false,model:null,maxSeconds:30})).then(value=>{if(!abort.signal.aborted){setStatus(value);setStatusError('');}}).catch(error=>{if(!abort.signal.aborted)setStatusError(String(error));});return()=>abort.abort();},[speech]);
  useEffect(refresh,[refresh]);
  useEffect(()=>()=>speech?.dispose?.(),[speech]);
  useEffect(()=>{
    if(!committing.current&&anchor.current!==key&&phaseRef.current!=='idle')cancel('Context changed. Recording/request cancelled; try again in this view.');
    stopOutput();
  },[key,cancel,stopOutput]);
  useEffect(()=>{if(disabled){if(phaseRef.current!=='idle')cancel('Recording/request cancelled when the prepared-view dialog opened.');else stopOutput();}},[disabled,cancel,stopOutput]);
  useEffect(()=>{
    const escape=(event:KeyboardEvent)=>{if(event.key==='Escape'&&phaseRef.current!=='idle'){event.preventDefault();event.stopImmediatePropagation();cancel();}};
    const blur=()=>{if(phaseRef.current!=='idle')cancel('Recording/request cancelled when the window lost focus.');else stopOutput();};
    const hidden=()=>{if(document.hidden)blur();};
    document.addEventListener('keydown',escape,true);window.addEventListener('blur',blur);document.addEventListener('visibilitychange',hidden);
    return()=>{generation.current++;controller.current?.abort();recording.current?.cancel();localOutput.stop();document.removeEventListener('keydown',escape,true);window.removeEventListener('blur',blur);document.removeEventListener('visibilitychange',hidden);};
  },[cancel,stopOutput]);
  const speak=useCallback((text:string)=>{
    stopOutput();const ok=localOutput.speak(shortSpeech(text),live.current.language,()=>setSpeaking(false),error=>setOutputError(error));setSpeaking(ok);
  },[stopOutput]);

  const submit=useCallback(async(utterance:string,choice?:Command,capturedKey?:string,ask=false)=>{
    const userUtterance=utterance;
    const state=live.current;if(state.disabled||!utterance.trim())return;
    if(capturedKey&&capturedKey!==state.key){cancel('Context changed. The transcript was retained; review it before running.');return;}
    controller.current?.abort();recording.current?.cancel();recording.current=null;stopOutput();
    const token=++generation.current,abort=new AbortController();controller.current=abort;anchor.current=state.key;setState('executing');
    committing.current=false;
    const commit=(action:()=>void)=>{committing.current=true;flushSync(action);};
    const base=state.frame,ctx=structuredClone(state.context),previous=turns.at(-1);
    let reply='',choices:Choice[]=[],request:VoicePreparedRequest|undefined;
    const active=()=>token===generation.current&&!abort.signal.aborted;
    try{
      let resolved=choice;
      const ordinal=followUpIndex(utterance,state.language);
      if(!resolved&&ordinal!==null&&previous?.choices.length){
        if(previous.anchor!==state.key)throw new Error('Context changed. Ask again to refresh the follow-up choices.');
        const follow=previous.choices[ordinal];
        if(!follow)throw new Error('That follow-up option is unavailable. Choose one of the visible questions.');
        resolved=follow.command;
        if(follow.utterance)utterance=follow.utterance;
      }
      const result=ask||utterance.trimStart().startsWith('?')?{kind:'request' as const,message:''}:resolved?{kind:'command' as const,command:resolved}:interpret(utterance,snapshot,base,state.language);
      if(result.kind==='request'){
        if(source.discuss){
          // Every LLM call is backed by a rendered, explicit Ask row, including
          // the push-to-talk and keyboard shortcut paths.
          flushSync(()=>{setInput(userUtterance);setForceAsk(true);setSuggestions(true);});
          if(!suggestionPanel.current?.querySelector('[data-testid="atlas-ask"]'))throw new Error('Open the Ask suggestion before sending.');
          const elementId=contextRemoved?null:(base.selection?.kind==='element'?base.selection.id:null);
          const subject=elementId??'the model';setMessage(`Asking the analyst about ${subject}…`);
          committing.current=true;flushSync(()=>state.actions.discuss?.(elementId));
          setSuggestions(false);
          await source.discuss.ask({elementId,message:utterance.replace(/^\s*\?\s*/,''),context:{...ctx,selectedElementIds:elementId?[elementId]:[]}},abort.signal);
          if(active()){setMessage('Answer ready — open Discuss');setState('idle');controller.current=null;}
          committing.current=false;return;
        }
        request=producerRequest(utterance,state.language,ctx,previous?.anchor===state.key?previous.id:null);reply=result.message;
        choices=[{label:'Load scenario demo',command:{kind:'demo',id:'scenario-investigation'}},{label:'Load coverage demo',command:{kind:'demo',id:'coverage-sample'}}];
      }else if(result.kind==='choices'){reply=result.message;choices=result.choices;}
      else if(result.kind==='notice')reply=result.message;
      else {
        const command=result.command,a=state.actions;
        switch(command.kind){
          case 'back':commit(()=>a.back());break;
          case 'close':commit(()=>a.close());reply='Details closed.';break;
          case 'stop':reply='Speech stopped.';break;
          case 'summary':reply=shortSpeech(summarize(snapshot,base));break;
          case 'scope':commit(()=>a.scope(command.value));break;
          case 'element':commit(()=>a.reveal(command.id));reply=`Open ${command.id}. If it is outside the slice, choose Open in whole project on the canvas or Keep slice.`;break;
          case 'aspect':commit(()=>a.aspect(command.id));break;
          case 'representation':commit(()=>a.representation(command.value));break;
          case 'lens':commit(()=>a.lens(command.id));break;
          case 'hop':{
            const selected=base.selection,path=selected?.kind==='trace'?base.preparedView?.traces?.paths.find(p=>p.id===selected.pathId):undefined;
            if(!path||selected?.kind!=='trace')reply='Select a prepared trace first.';
            else {const hop=selected.hop===null?(command.offset===1?0:path.relationshipIds.length-1):selected.hop+command.offset;
              if(hop<0||hop>=path.relationshipIds.length)reply='You are at the end of the supplied trace.';
              else commit(()=>a.investigate('traces',{kind:'trace',pathId:path.id,hop}));}
            break;
          }
          case 'links':case 'code':{
            const ids=ctx.selectedElementIds,records=snapshot.relationships.filter(r=>ids.includes(r.source)||ids.includes(r.target));
            if(!ids.length){reply='Select an element or trace hop first.';break;}
            if(command.kind==='links'){commit(()=>a.links(records.map(r=>r.id)));reply=`${records.length} captured relationship records for the selection, including incoming and outgoing links.`;break;}
            const byId=new Map(snapshot.elements.map(e=>[e.id,e]));
            const targets=[...new Set(records.flatMap(r=>[r.source,r.target]).filter(id=>byId.get(id)?.aspect==='implementation'))];
            choices=targets.slice(0,8).map(id=>({label:`${id} · ${byId.get(id)?.title}`,command:{kind:'element',id}}));
            reply=targets.length?`${targets.length} directly linked implementation elements. Which one should I open?${targets.length>8?' Showing the first eight; open another by canonical ID.':''}`:'No directly linked implementation element was captured. This does not prove an implementation gap.';
            break;
          }
          case 'demo':{
            const catalog=await source.prepared(abort.signal);
            if(!active())return;
            if(live.current.key!==state.key){cancel('Context changed. Demo loading cancelled.');return;}
            if(catalog.sourceRevision!==ctx.sourceRevision)throw new Error('Project capture changed. Reload before loading a demo.');
            const view=catalog.fixtures.find(v=>v.id===command.id)?.validation.view;if(!view)throw new Error('Demo is unavailable for this project.');
            commit(()=>a.prepare(view));break;
          }
        }
      }
      // Navigation commits synchronously above. A requestAnimationFrame is not
      // a React commit barrier under concurrent rendering; replies must use the
      // resulting frame even when the main thread is busy.
      if(!active())return;
      const next=live.current;
      committing.current=false;
      if(!reply)reply=shortSpeech(summarize(snapshot,next.frame));
      if(!choices.length&&!request&&next.frame.preparedView?.narration)choices=next.frame.preparedView.narration.followUps.map(f=>({label:f.question,utterance:f.utterance}));
      const turn:Turn={id:request?.requestId??crypto.randomUUID(),utterance:userUtterance,reply,anchor:next.key,choices,request};
      setSuggestions(false);setInput(userUtterance);anchor.current=next.key;setTurns(values=>[...values.slice(-7),turn]);setMessage(reply);setState('idle');controller.current=null;
      if(result.kind==='command'&&result.command.kind==='summary'||state.speakReplies&&!(result.kind==='command'&&result.command.kind==='stop'))speak(reply);
    }catch(error){committing.current=false;if(active()){setState('idle');setMessage(error instanceof Error?error.message:String(error));}}
  },[snapshot,turns,cancel,speak,stopOutput,source,setInput,contextRemoved]);
  const submitRef=useRef(submit);submitRef.current=submit;
  const finishRef=useRef<()=>void>(()=>{});
  const finish=useCallback(async()=>{
    const state=live.current,token=generation.current,capturedKey=anchor.current;
    if(phaseRef.current==='permission'){cancel('Released before microphone was ready. Hold again after granting permission.');return;}
    if(phaseRef.current!=='recording')return;
    setState('transcribing');
    if(state.mode==='demo'){setInput(state.demo);await submitRef.current(state.demo,undefined,capturedKey);return;}
    const activeWeb=webSpeech.current;
    if(activeWeb){
      webSpeech.current=null;
      try{
        const transcript=await activeWeb.finish();
        if(token!==generation.current||controller.current?.signal.aborted)return;
        setInput(transcript);await submitRef.current(transcript,undefined,capturedKey);
      }catch(error){if(token===generation.current){setState('idle');setMessage(error instanceof Error?error.message:String(error));}}
      return;
    }
    const current=recording.current;recording.current=null;if(!current)return;
    try{
      const audio=await current.finish();const abort=controller.current;
      if(token!==generation.current||!abort||abort.signal.aborted)return;
      const result=await speech!.transcribe(audio,state.language,abort.signal);
      if(token!==generation.current||abort.signal.aborted)return;
      setInput(result.transcript);await submitRef.current(result.transcript,undefined,capturedKey);
    }catch(error){if(token===generation.current){setState('idle');setMessage(error instanceof Error?error.message:String(error));}}
  },[cancel,speech]);finishRef.current=()=>{void finish();};
  const begin=useCallback(async()=>{
    const state=live.current;if(state.disabled||state.paidRequired||(state.mode==='local'&&(!state.speechReady||micPermission==='denied'))||phaseRef.current!=='idle')return;
    stopOutput();const token=++generation.current,abort=new AbortController();controller.current=abort;anchor.current=state.key;
    if(state.mode==='demo'){setState('recording');setMessage('Demo input · no microphone is used. Release to run the configured transcript.');return;}
    if(state.browserSpeechFallback){
      setState('recording');setMessage('Listening via browser speech… release to finish. Escape cancels.');
      try{webSpeech.current=startWebSpeechRecognition(state.language,abort.signal);}
      catch(error){if(token===generation.current){setState('idle');setMessage(error instanceof Error?error.message:String(error));}}
      return;
    }
    setState('permission');setMessage('Waiting for microphone… keep holding to talk.');
    try{const capture=await recordPcm(abort.signal,()=>finishRef.current());
      if(token!==generation.current||abort.signal.aborted){capture.cancel();return;}
      recording.current=capture;setState('recording');setMessage('Listening… release to finish. Escape cancels. Maximum 30 seconds.');
    }catch(error){if(token===generation.current){setState('idle');setMessage(error instanceof Error?error.message:String(error));}}
  },[stopOutput,micPermission]);
  const exportRequest=(request:VoicePreparedRequest)=>{const url=URL.createObjectURL(new Blob([JSON.stringify(request,null,2)+'\n'],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='voice-prepared-request.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
  const busy=phase!=='idle',recordingNow=phase==='permission'||phase==='recording';
  return <section className="voice-panel" aria-label="Voice and commands" data-testid="voice-panel" data-spec-id="REQ-182" data-phase={phase}>
    <div className="voice-controls" data-spec-id="REQ-176">
      <form ref={searchForm} className="search" onSubmit={event=>{event.preventDefault();const row=suggestionPanel.current?.querySelectorAll<HTMLButtonElement>('button')[highlighted];if(showSuggestions&&row)row.click();else void submit(input);}} onBlur={event=>{if(!event.currentTarget.contains(event.relatedTarget))setSuggestions(false);}}>
      <label className="sr-only" htmlFor={inputId}>Search by ID or title</label><label className="sr-only" htmlFor={inputId}>Command or transcript</label>{mode==='demo'&&<label className="sr-only" htmlFor={inputId}>Demo transcript</label>}
      <span aria-hidden="true">⌕</span>{selectedId&&!contextRemoved&&<span className="ask-context" data-testid="atlas-ask-context" title={selectedId}><code>{selectedId}</code><button type="button" aria-label="Remove question context" onClick={()=>setContextRemoved(true)}>×</button></span>}<input id={inputId} data-atlas-omnibox="true" placeholder={askedElement?`Search, or ask about ${askedElement}…`:'Find an element or ask about the model…'} value={input} maxLength={2000} disabled={disabled} aria-controls={showSuggestions?suggestionId:undefined} aria-expanded={showSuggestions} onFocus={()=>setSuggestions(true)} onKeyDown={event=>{
        if(event.key==='Enter'&&(event.metaKey||event.ctrlKey)){event.preventDefault();void submit(input,undefined,undefined,true);}
        if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();setSuggestions(true);const length=suggestionPanel.current?.querySelectorAll('button').length??1;setHighlighted(value=>(value+(event.key==='ArrowDown'?1:-1)+length)%length);}
        if(event.key==='Escape'&&showSuggestions){event.preventDefault();event.stopPropagation();setSuggestions(false);}
      }} onChange={event=>{setInput(event.target.value);setForceAsk(false);setHighlighted(0);setSuggestions(true);}}/>
      {!paidRequired&&<button type="button" className={'voice-mic '+(recordingNow?'listening':'')} data-testid="push-to-talk" disabled={disabled||(mode==='local'&&(!speechReady||micPermission==='denied'))||(!recordingNow&&busy)} title={mode==='local'&&micPermission==='denied'?'Allow microphone access in your browser to talk':mode==='local'&&!speechReady?'Voice input is not available on this server':'Hold to talk'} aria-label="Hold to talk" aria-pressed={recordingNow}
        onPointerDown={event=>{if(event.button!==0||disabled||(mode==='local'&&(!speechReady||micPermission==='denied')))return;event.preventDefault();event.currentTarget.setPointerCapture(event.pointerId);void begin();}}
        onPointerUp={event=>{event.preventDefault();void finish();if(event.currentTarget.hasPointerCapture(event.pointerId))event.currentTarget.releasePointerCapture(event.pointerId);}}
        onPointerCancel={()=>cancel('Pointer gesture cancelled.')} onLostPointerCapture={()=>{if(phaseRef.current==='recording'||phaseRef.current==='permission')cancel('Microphone hold cancelled.');}}
        onKeyDown={event=>{if((event.key===' '||event.key==='Enter')&&!event.repeat){event.preventDefault();void begin();}}}
        onKeyUp={event=>{if(event.key===' '||event.key==='Enter'){event.preventDefault();void finish();}}}>
        <span aria-hidden="true">{recordingNow?'●':'🎙'}</span><span className="voice-button-label">{mode==='demo'?'Hold demo':'Hold to talk'}</span>
      </button>}
      {/* Run always runs the typed command; Enter (the form submit) picks the highlighted suggestion. SRC-BUG-1117 */}
      <button type="button" className="voice-run" aria-label="Run" title="Run" disabled={disabled||busy||!input.trim()} onClick={()=>void submit(input)}><svg className="voice-run-icon" aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="m8 5 11 7-11 7Z"/></svg><span className="voice-run-label">Run</span></button>
      {showSuggestions&&<div ref={suggestionPanel} id={suggestionId} className="search-results" popover="manual" aria-label="Search suggestions">{askVisible&&<button type="button" data-testid="atlas-ask" data-spec-id="CON-135" onClick={()=>void submit(input,undefined,undefined,true)}>✦ Ask the analyst about {askedElement??'the model'}: {input}<small>⌘/Ctrl ↵</small></button>}{searchResults??<button type="button" onClick={()=>void submit(input)}>Run command: {input}</button>}</div>}
      </form>
      <button className="voice-summary" aria-label="Read summary" title="Read summary" disabled={disabled||busy} onClick={()=>{const summary=shortSpeech(summarize(snapshot,frame));setMessage(summary);speak(summary);}}><svg className="voice-compact-icon" aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M11 5 6 9H3v6h3l5 4V5Z"/><path d="M15 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14"/></svg><span className="voice-button-label">Read summary</span></button>
      {(busy||speaking)&&<button onClick={()=>cancel()}>Stop</button>}
      <button className="voice-conversation" aria-label="Conversation" title="Conversation" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}><svg className="voice-compact-icon" aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M21 11a8 8 0 0 1-8 8H7l-4 3V11a8 8 0 0 1 8-8h2a8 8 0 0 1 8 8Z"/><path d="M7 10h10M7 14h6"/></svg><span className="voice-button-label">Conversation {expanded?'▾':'▴'}</span></button>
    </div>
    <p className={'voice-message'+(message||lastTurn||outputError?'':' voice-hint')} role="status" aria-label="Voice command status" data-testid="voice-message" title={message||lastTurn||outputError?undefined:'Search the model, or type a command or question.'}>{lastTurn&&<strong className="voice-transcript" data-testid="speech-transcript">{lastTurn.utterance}</strong>}{message||(lastTurn||outputError?'':'Search the model, or type a command or question.')}{outputError&&<span style={{display:'block'}} data-testid="speech-output-status">{outputError}</span>}</p>
    {lastTurn&&lastTurn.choices.length>0&&<div className="voice-followups" data-testid="voice-followups">{lastTurn.choices.map((choice,i)=><button key={i} disabled={disabled||busy||lastTurn.anchor!==key} onClick={()=>void submit(choice.utterance??choice.label,choice.command,lastTurn.anchor)}>{choice.label}</button>)}{lastTurn.anchor!==key&&<span>Context changed. Ask again to refresh these choices.</span>}</div>}
    {lastTurn?.request&&<button className="voice-export" onClick={()=>exportRequest(lastTurn.request!)}>Export analytics request</button>}
    {expanded&&<div className="voice-expanded">
      <div className="voice-settings"><label>Input <select aria-label="Speech input" value={mode} onChange={event=>{cancel();setMode(event.target.value);}}><option value="local">Local Whisper</option><option value="demo">Demo transcript · no microphone</option></select></label>
        <label>Language <select aria-label="Speech language" value={language} onChange={event=>{cancel();setLanguage(event.target.value);}}>{voiceLocales.map(locale=><option key={locale.id} value={locale.id}>{locale.label}</option>)}</select></label>
        <label><input type="checkbox" checked={speakReplies} onChange={event=>setSpeakReplies(event.target.checked)}/>Speak replies using a local voice</label>
        <button onClick={()=>refresh()}>Check model</button>
      </div>
      <p className="voice-provider" data-testid="speech-status">{paidRequired?'Voice input is available in paid editions only.':mode==='demo'?'Deterministic demo input; speech recognition is bypassed.':status?.ready?`${status.engine} · ${status.model} · up to ${status.maxSeconds}s · ${speech?.kind==='browser-whisper'?'recognition in this browser':speech?.kind==='cloud'?'cloud recognition through the host':'recognition on the configured host'}`:browserSpeechFallback?'Browser speech recognition · ready':statusError||status?.engine||'Speech is unavailable. Search and typed commands work now.'}</p>
      {mode==='demo'&&<p>Use the shared field above as the demo transcript; hold and release its microphone button.</p>}
      <p className="voice-help">Try: open DSC-029; show links; show code for this; show traces; next step; show WIP; show priorities; show gaps; show ER model; back. Demo data loads only with “load scenario demo” or “load coverage demo”.</p>
      <ol className="voice-history" aria-label="Conversation history">{turns.map(turn=><li key={turn.id}><strong>{turn.utterance}</strong><p>{turn.reply}</p>{turn.request&&<button onClick={()=>exportRequest(turn.request!)}>Export request</button>}</li>)}</ol>
    </div>}
  </section>;
}
