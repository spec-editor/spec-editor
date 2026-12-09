import type {SpeechInputPort} from './providers';
import type {SpeechSettings} from '../embedding/host-api';
import {moduleWorker} from '../workers/create-worker';
import workerUrl from './whisper.worker.ts?worker&url';
const downloads=new Map<string,Promise<ArrayBuffer>>();
async function modelBytes(settings:SpeechSettings){
  if(!settings.modelUrl||!settings.modelSha256)throw new Error('Browser Whisper needs a model URL and SHA-256');
  const key=settings.modelUrl+'|'+settings.modelSha256;
  let pending=downloads.get(key);if(pending)return pending;
  pending=(async()=>{
    const cache='caches' in window?await caches.open('spec-editor-atlas-whisper-v1'):null;
    const cacheKey=new URL(settings.modelUrl!,location.href);cacheKey.searchParams.set('atlas-sha256',settings.modelSha256!);
    let response=await cache?.match(cacheKey),downloaded=false;
    if(!response){response=await fetch(settings.modelUrl!);downloaded=true;}if(!response.ok)throw new Error('Browser speech model download failed');
    const bytes=await response.arrayBuffer(),hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(n=>n.toString(16).padStart(2,'0')).join('');
    if(hash!==settings.modelSha256!.toLowerCase())throw new Error('Browser speech model checksum mismatch');
    if(downloaded)await cache?.put(cacheKey,new Response(bytes));return bytes;
  })();downloads.set(key,pending);try{return await pending;}finally{if(downloads.get(key)===pending)downloads.delete(key);}
}
export function browserWhisper(settings:SpeechSettings):SpeechInputPort {
  let worker:Worker|undefined,ready:Promise<void>|undefined,sequence=0,generation=0;
  const pending=new Map<number,{resolve:(value:any)=>void;reject:(error:Error)=>void}>();
  function stop(){generation++;worker?.terminate();worker=undefined;ready=undefined;for(const p of pending.values())p.reject(new Error('Browser recognition cancelled'));pending.clear();}
  const request=(kind:string,value:unknown,transfer:Transferable[]=[])=>new Promise<any>((resolve,reject)=>{const id=++sequence;pending.set(id,{resolve,reject});worker!.postMessage({id,kind,value},transfer);});
  function initialize(){if(ready)return ready;const token=generation;ready=(async()=>{
    if(!settings.runtimeModuleUrl)throw new Error('Browser Whisper needs a runtime module URL');
    const original=await modelBytes(settings);if(token!==generation)throw new DOMException('Cancelled','AbortError');
    const bytes=original.slice(0);worker=moduleWorker(new URL(workerUrl,import.meta.url));
    worker.onmessage=({data})=>{const p=pending.get(data.id);if(!p)return;pending.delete(data.id);if(data.error)p.reject(new Error(data.error));else p.resolve(data.value);};
    worker.onerror=e=>{for(const p of pending.values())p.reject(new Error(e.message));pending.clear();};
    await request('init',{runtimeModuleUrl:new URL(settings.runtimeModuleUrl,location.href).href,model:bytes},[bytes]);
  })().catch(error=>{if(token===generation)stop();throw error;});return ready;}
  return {kind:'browser-whisper',dispose:stop,async status(){try{await initialize();return {engine:'browser-whisper-wasm',ready:true,model:settings.modelUrl??null,maxSeconds:30};}catch(e){return {engine:String(e),ready:false,model:null,maxSeconds:30};}},
    async transcribe(audio,language,signal){await initialize();if(signal.aborted)throw new DOMException('Cancelled','AbortError');const cancel=()=>stop();signal.addEventListener('abort',cancel,{once:true});try{const bytes=await audio.arrayBuffer(),start=performance.now(),transcript=await request('transcribe',{audio:bytes,language},[bytes]);return {transcript,language,engine:'browser-whisper-wasm',processingMs:performance.now()-start};}finally{signal.removeEventListener('abort',cancel);}},
  };
}
