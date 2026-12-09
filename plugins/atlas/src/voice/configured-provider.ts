import type {HostSpeechPort} from '../embedding/host-api';
import type {SpeechInputPort} from './providers';
import {browserWhisper} from './browser-provider';
export function configuredSpeech(port:HostSpeechPort|undefined):SpeechInputPort|undefined {
  if(!port||port.settings.provider==='none')return undefined;
  return port.settings.provider==='browser-whisper'?browserWhisper(port.settings):{kind:port.settings.provider,status:signal=>port.status(signal),transcribe:(audio,language,signal)=>port.transcribe(audio,language,signal)};
}
