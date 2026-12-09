import {readConfig} from './config.mjs';
const config=readConfig();
import {chromium} from '@playwright/test';
import fs from 'node:fs';
import {createHash} from 'node:crypto';
import assert from 'node:assert/strict';
const base=process.env.VIZ_URL??config.webOrigin;
const root=new URL('../',import.meta.url).pathname;
const model=root+'.local/models/ggml-base.bin',sha=createHash('sha256').update(fs.readFileSync(model)).digest('hex');
const browser=await chromium.launch();
try{
  const page=await browser.newPage();await page.goto(base);await page.getByTestId('aspect-data_entities').waitFor();
  const result=await page.evaluate(async({root,sha})=>{
    WebAssembly.instantiateStreaming=async()=>{throw new Error('Streaming is deliberately unavailable');};
    const {browserWhisper}=await import('/src/voice/browser-provider.ts');
    const settings={provider:'browser-whisper',modelUrl:'/@fs'+root+'.local/models/ggml-base.bin',modelSha256:sha,runtimeModuleUrl:'/@fs'+root+'.local/browser-speech/runtime.js'};
    const provider=browserWhisper(settings),start=performance.now(),status=await provider.status();if(!status.ready)throw new Error(status.engine);
    const loaded=performance.now(),audio=await(await fetch('/@fs'+root+'.local/browser-speech/input.wav')).blob();
    const transcript=await provider.transcribe(audio,'en',new AbortController().signal);provider.dispose?.();return {crossOriginIsolated,initializationMs:loaded-start,transcript};
  },{root,sha});assert.match(result.transcript.transcript,/open data entities/i);console.log(JSON.stringify({realBrowserWhisper:'passed',...result},null,2));
  fs.writeFileSync('docs/embedding/browser-speech-metrics.json',JSON.stringify(result,null,2)+'\n');
}finally{await browser.close();}
