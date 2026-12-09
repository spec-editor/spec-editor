import type {Command} from './commands';
import type {VoiceLocale} from './locale';

/** Each module registers itself through the build's file discovery.
 *  @implements WID-071 -- typed explicitly: the host's Next build type-checks this file without Vite's glob generic. */
export const voiceLocales:VoiceLocale[]=Object.values(import.meta.glob('./locales/*.ts',{eager:true,import:'default'}) as Record<string,VoiceLocale>);
export const defaultVoiceLocale=voiceLocales.find(locale=>locale.default)!;
if(!defaultVoiceLocale||voiceLocales.filter(locale=>locale.default).length!==1||new Set(voiceLocales.map(locale=>locale.id)).size!==voiceLocales.length)throw new Error('Voice locales require unique IDs and exactly one default.');
export function voiceLocale(language:string):VoiceLocale {
  const id=language.toLowerCase().split(/[-_]/)[0];
  return voiceLocales.find(locale=>locale.id===id)??defaultVoiceLocale;
}
export function normalizeUtterance(text:string){return text.toLowerCase().trim().replace(/[.!?]+$/,'');}
export function matchPhrase(locale:VoiceLocale,kind:Command['kind'],text:string){
  for(const phrase of locale.commands[kind]){const match=text.match(new RegExp(phrase.pattern,'iu'));if(match)return {phrase,match};}
  return null;
}
export function followUpIndex(text:string,language=defaultVoiceLocale.id):number|null {
  const index=voiceLocale(language).confirmations.findIndex(pattern=>new RegExp(pattern,'iu').test(normalizeUtterance(text)));
  return index<0?null:index;
}
