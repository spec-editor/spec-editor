import type {SpeechStatus,SpeechTranscript} from '../contracts';
import workletUrl from './pcm.worklet.js?worker&url';

export interface SpeechInputPort {
  kind?:'browser-whisper'|'host-whisper'|'cloud';
  dispose?():void;
  status(signal?:AbortSignal):Promise<SpeechStatus>;
  transcribe(audio:Blob,language:string,signal:AbortSignal):Promise<SpeechTranscript>;
}

export function encodeWav(samples:Float32Array):Blob {
  const buffer=new ArrayBuffer(44+samples.length*2),view=new DataView(buffer);
  const text=(offset:number,value:string)=>{for(let i=0;i<value.length;i++)view.setUint8(offset+i,value.charCodeAt(i));};
  text(0,'RIFF');view.setUint32(4,36+samples.length*2,true);text(8,'WAVE');text(12,'fmt ');view.setUint32(16,16,true);
  view.setUint16(20,1,true);view.setUint16(22,1,true);view.setUint32(24,16000,true);view.setUint32(28,32000,true);view.setUint16(32,2,true);view.setUint16(34,16,true);
  text(36,'data');view.setUint32(40,samples.length*2,true);
  samples.forEach((sample,i)=>{const n=Math.max(-1,Math.min(1,sample));view.setInt16(44+i*2,n<0?n*32768:n*32767,true);});
  return new Blob([buffer],{type:'audio/wav'});
}

export interface Recording {finish():Promise<Blob>;cancel():void;}
// Abort includes the getUserMedia permission race: a late stream is stopped
// before any AudioContext or source is created.
export async function recordPcm(signal:AbortSignal,onLimit:()=>void):Promise<Recording> {
  if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia)throw new Error('Microphone requires localhost or HTTPS. Typed commands and the demo work here.');
  const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true},video:false});
  const stopTracks=()=>stream.getTracks().forEach(track=>track.stop());
  if(signal.aborted){stopTracks();throw new DOMException('Cancelled','AbortError');}
  let context:AudioContext;
  try{context=new AudioContext({sampleRate:16000});}catch(error){stopTracks();throw error;}
  let source:MediaStreamAudioSourceNode|undefined,node:AudioWorkletNode|undefined,sink:GainNode|undefined;
  const chunks:Float32Array[]=[];let size=0,closed=false;
  const close=()=>{if(closed)return;closed=true;stopTracks();source?.disconnect();node?.disconnect();sink?.disconnect();void context.close();signal.removeEventListener('abort',cancel);};
  const cancel=()=>{chunks.length=0;close();};
  signal.addEventListener('abort',cancel,{once:true});
  try{
    await context.audioWorklet.addModule(workletUrl);
    if(signal.aborted)throw new DOMException('Cancelled','AbortError');
    source=context.createMediaStreamSource(stream);node=new AudioWorkletNode(context,'viz-pcm');sink=context.createGain();sink.gain.value=0;
    node.port.onmessage=({data}:MessageEvent<Float32Array>)=>{
      if(closed)return;
      const available=Math.max(0,Math.floor(context.sampleRate*30)-size);
      const chunk=data.subarray(0,available);chunks.push(chunk);size+=chunk.length;
      if(size>=context.sampleRate*30)onLimit();
    };
    source.connect(node);node.connect(sink);sink.connect(context.destination);await context.resume();
    if(signal.aborted)throw new DOMException('Cancelled','AbortError');
  }catch(error){cancel();throw error;}
  return {cancel,async finish(){
    close();if(size<context.sampleRate*.2){chunks.length=0;throw new Error('Hold to talk for at least 0.2 seconds.');}
    let samples=new Float32Array(size);let offset=0;for(const chunk of chunks){samples.set(chunk,offset);offset+=chunk.length;}chunks.length=0;
    if(context.sampleRate!==16000){
      const offline=new OfflineAudioContext(1,Math.ceil(size*16000/context.sampleRate),16000),input=offline.createBuffer(1,size,context.sampleRate);
      input.copyToChannel(samples,0);const player=offline.createBufferSource();player.buffer=input;player.connect(offline.destination);player.start();
      samples=new Float32Array((await offline.startRendering()).getChannelData(0));
    }
    if(signal.aborted)throw new DOMException('Cancelled','AbortError');return encodeWav(samples.subarray(0,480000));
  }};
}

export interface SpeechOutputPort {speak(text:string,language:string,onEnd:()=>void,onError:(message:string)=>void):boolean;stop():void;}
let outputGeneration=0;
export const localOutput:SpeechOutputPort={
  stop(){outputGeneration++;window.speechSynthesis?.cancel();},
  speak(text,language,onEnd,onError){
    if(!('speechSynthesis' in window)){onError('Speech output is unavailable. The summary remains visible.');return false;}
    const voices=window.speechSynthesis.getVoices().filter(voice=>voice.localService&&voice.lang.toLowerCase().startsWith(language));
    if(!voices.length){onError(`No local ${language} voice is installed. The summary remains visible.`);return false;}
    this.stop();const token=outputGeneration,utterance=new SpeechSynthesisUtterance(text);utterance.voice=voices[0];utterance.lang=voices[0].lang;
    utterance.onend=()=>{if(token===outputGeneration)onEnd();};utterance.onerror=event=>{if(token!==outputGeneration)return;if(event.error!=='canceled'&&event.error!=='interrupted')onError('Local speech output stopped.');onEnd();};
    window.speechSynthesis.speak(utterance);return true;
  },
};
