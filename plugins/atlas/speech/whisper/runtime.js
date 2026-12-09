import createModule from './atlas-whisper.js';
// A single worker owns one model/context. No pthreads, SharedArrayBuffer,
// cross-origin isolation, remote audio transport or global page Module object.
export async function createWhisper({model}) {
  const response=await fetch(new URL('./atlas-whisper.wasm',import.meta.url));if(!response.ok)throw new Error('Whisper runtime download failed');
  const wasmBinary=new Uint8Array(await response.arrayBuffer());
  const module=await createModule({wasmBinary,locateFile:path=>new URL(path,import.meta.url).href,print:()=>{},printErr:()=>{}});
  module.FS.writeFile('/model.bin',model);
  const context=module.createContext('/model.bin');module.FS.unlink('/model.bin');
  if(!context)throw new Error('Whisper model could not be initialized');
  return {async transcribe(samples,language){const text=module.transcribeAudio(context,samples,language).trim();if(!text)throw new Error('No speech recognized');return text;},dispose(){module.releaseContext(context);}};
}
