interface Recognizer {transcribe(samples:Float32Array,language:string):Promise<string>}
let recognizer:Recognizer|undefined;
self.onmessage=async({data})=>{try{if(data.kind==='init'){
  const runtime=await import(/* @vite-ignore */ data.value.runtimeModuleUrl);
  if(typeof runtime.createWhisper!=='function')throw new Error('Speech runtime must export createWhisper({model})');
  recognizer=await runtime.createWhisper({model:new Uint8Array(data.value.model)});self.postMessage({id:data.id,value:true});
}else if(data.kind==='transcribe'){
  if(!recognizer)throw new Error('Browser speech runtime is not ready');
  const view=new DataView(data.value.audio);if(view.getUint32(24,true)!==16000||view.getUint16(22,true)!==1||view.getUint16(34,true)!==16)throw new Error('Speech input must be 16 kHz mono PCM16 WAV');
  const pcm=new Float32Array((view.byteLength-44)/2);for(let i=0;i<pcm.length;i++)pcm[i]=view.getInt16(44+i*2,true)/32768;
  self.postMessage({id:data.id,value:await recognizer.transcribe(pcm,data.value.language)});
}}catch(e){self.postMessage({id:data.id,error:e instanceof Error?e.message:String(e)});}};
