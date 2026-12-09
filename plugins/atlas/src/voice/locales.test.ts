import {expect,test} from 'vitest';
import {readFileSync} from 'node:fs';
import type {PreparedView,Snapshot} from '../contracts';
import {initialNavigation} from '../navigation/state';
import {canonicalSpokenId,interpret} from './commands';
import {defaultVoiceLocale,followUpIndex,voiceLocale,voiceLocales} from './locales';

const view:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/scenario-investigation.json',import.meta.url),'utf8'));
const snapshot={aspects:[{id:'data_entities',title:'Data Entities'}],elements:[{id:'DSC-007',title:'Login'},{id:'CA-030',title:'Example Class'}],relationships:[]} as unknown as Snapshot;
const coverageView:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/coverage-sample.json',import.meta.url),'utf8'));
const frame={...initialNavigation.current,preparedView:{...view,coverage:coverageView.coverage}};
const kinds=['back','close','summary','stop','scope','element','aspect','representation','hop','demo','links','code','lens'].sort();

for(const locale of voiceLocales){
  test(`${locale.id}: all command kinds, phrases, confirmations and number words satisfy the locale contract`,()=>{
    expect(Object.keys(locale.commands).sort()).toEqual(kinds);
    expect([...new Set(locale.examples.map(example=>example.command.kind))].sort()).toEqual(kinds);
    for(const phrases of Object.values(locale.commands)){
      expect(phrases.length).toBeGreaterThan(0);
      for(const phrase of phrases)expect(()=>new RegExp(phrase.pattern,'iu')).not.toThrow();
    }
    for(const example of locale.examples)expect(interpret(example.utterance,snapshot,frame,locale.id),example.utterance).toEqual({kind:'command',command:example.command});
    for(const example of locale.spokenIds)expect(canonicalSpokenId(example.utterance,locale.id)).toBe(example.id);
    for(const [word,digit] of Object.entries(locale.numberWords))expect(canonicalSpokenId(`CA ${word}`,locale.id)).toBe(`CA-${digit.padStart(3,'0')}`);
    for(let i=0;i<locale.confirmations.length;i++)expect(followUpIndex(String(i+1),locale.id)).toBe(i);
    locale.confirmationExamples.forEach((phrase,index)=>expect(followUpIndex(phrase,locale.id)).toBe(index));
    expect(followUpIndex('unmatched phrase',locale.id)).toBeNull();
    expect(voiceLocale(`${locale.id.toUpperCase()}-XX`)).toBe(locale);
  });
}
test('parser and UI contain no language-specific vocabulary or language IDs',()=>{
  for(const file of ['./commands.ts','../ui/VoicePanel.tsx']){
    const source=readFileSync(new URL(file,import.meta.url),'utf8');
    for(const locale of voiceLocales)expect(source).not.toMatch(new RegExp(`['"]${locale.id}['"]`));
  }
  expect(voiceLocale('unregistered')).toBe(defaultVoiceLocale);
});
