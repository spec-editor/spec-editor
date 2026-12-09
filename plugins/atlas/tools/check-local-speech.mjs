import {readConfig} from './config.mjs';
const config=readConfig();
// Real-model HTTP check, independent of browser capture mocks.
// Use --service for viz-speech, and start a fresh process to measure a cold first request.
// macOS can synthesize a command; elsewhere provide a mono 16 kHz PCM WAV path.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtemp,readFile,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const host=(process.env.VIZ_URL??config.hostOrigin).replace(/\/$/,'');
let audioPath,outputPath,service=false;
for(let i=2;i<process.argv.length;i++){
  const argument=process.argv[i];
  if(argument==='--service')service=true;
  else if(argument==='--output'){
    outputPath=process.argv[++i];assert(outputPath,'--output requires a JSON path.');
  }else if(argument==='--help'){
    console.log('VIZ_URL=http://127.0.0.1:4318 node tools/check-local-speech.mjs [command.wav] [--service] [--output metrics.json]');
    process.exit(0);
  }else{
    assert(!argument.startsWith('-'),`Unknown argument: ${argument}`);
    assert(!audioPath,'Provide only one PCM WAV path.');audioPath=argument;
  }
}

const synthesized=!audioPath;
if(synthesized){
  assert.equal(process.platform,'darwin','Provide a mono 16 kHz 16-bit WAV path on this platform.');
  const dir=await mkdtemp(join(tmpdir(),'viz-speech-'));audioPath=join(dir,'command.wav');
  execFileSync('/usr/bin/say',['-o',join(dir,'command.aiff'),'Show priorities']);
  execFileSync('/usr/bin/afconvert',['-f','WAVE','-d','LEI16@16000','-c','1',join(dir,'command.aiff'),audioPath]);
}

async function request(path,options={}){
  const started=performance.now();
  const response=await fetch(host+path,{...options,signal:options.signal??AbortSignal.timeout(40000)});
  const body=await response.json();
  return {status:response.status,body,roundTripMs:Math.round((performance.now()-started)*100)/100};
}
async function health(){
  const result=await request('/health');
  assert.equal(result.status,200,JSON.stringify(result.body));
  assert.deepEqual(result.body,{status:'ok',runtime:'rust',service:'viz-speech'});
  return result.body;
}
const initialHealth=service?await health():undefined;
const statusResponse=await request('/api/speech/status');
assert.equal(statusResponse.status,200,JSON.stringify(statusResponse.body));
const status=statusResponse.body;
assert(status.ready,'Configure an existing verified Whisper model; run npm run speech:setup if needed.');
assert.equal(status.maxSeconds,30);assert.equal(typeof status.engine,'string');assert.equal(typeof status.model,'string');

const audio=await readFile(audioPath);
const transcribe=(body,language='en')=>request('/api/speech/transcribe?language='+encodeURIComponent(language),{
  method:'POST',headers:{'Content-Type':'audio/wav'},body,
});
function assertTranscript(result){
  assert.equal(result.status,200,JSON.stringify(result.body));
  const transcript=result.body;
  assert.equal(typeof transcript.transcript,'string');
  assert(transcript.transcript.trim(),'The model returned an empty transcript.');
  assert.equal(transcript.language,'en');assert.equal(transcript.engine,status.engine);
  assert(Number.isFinite(transcript.processingMs)&&transcript.processingMs>=0,'Missing processing time.');
  if(synthesized)assert.match(transcript.transcript,/show priorities/i);
  return {...transcript,roundTripMs:result.roundTripMs};
}
// Each timing ends immediately after its transcript body is received. Rejection
// requests below are deliberately excluded from these recognition measurements.
const firstRequest=assertTranscript(await transcribe(audio));
const warmRequest=assertTranscript(await transcribe(audio));

function wav({samples=16000,rate=16000,channels=1,bits=16}={}){
  const blockAlign=channels*bits/8;
  const bytes=Buffer.alloc(44+samples*blockAlign);
  bytes.write('RIFF',0);bytes.writeUInt32LE(bytes.length-8,4);bytes.write('WAVEfmt ',8);
  bytes.writeUInt32LE(16,16);bytes.writeUInt16LE(1,20);bytes.writeUInt16LE(channels,22);
  bytes.writeUInt32LE(rate,24);bytes.writeUInt32LE(rate*blockAlign,28);
  bytes.writeUInt16LE(blockAlign,32);bytes.writeUInt16LE(bits,34);
  bytes.write('data',36);bytes.writeUInt32LE(bytes.length-44,40);
  return bytes;
}
const rejected=[];
async function rejects(name,body,expectedStatus,message,language='en'){
  const result=await transcribe(body,language);
  assert.equal(result.status,expectedStatus,`${name}: ${JSON.stringify(result.body)}`);
  assert.equal(typeof result.body.error,'string',`${name}: missing error message`);
  if(message)assert.match(result.body.error,message,`${name}: wrong reason`);
  rejected.push({name,status:result.status,error:result.body.error});
}
await rejects('malformed WAV','not a WAV',422,/WAV/i);
await rejects('unsupported language',audio,422,/English or Russian/i,'de');
await rejects('wrong sample rate',wav({rate:48000}),422,/16 kHz/i);
await rejects('stereo recording',wav({channels:2}),422,/mono/i);
await rejects('wrong sample depth',wav({bits:8}),422,/16.bit/i);
await rejects('below 0.2 s',wav({samples:3199}),422,/0\.2.*30/i);
await rejects('above 30 s',wav({samples:480001}),422,/0\.2.*30/i);
await rejects('silent recording',wav(),422,/audible speech/i);
// Silent boundary recordings reach the energy check, proving their duration is
// admitted without spending a decoder run on artificial 0.2 s / 30 s tones.
await rejects('0.2 s duration admitted, silence rejected',wav({samples:3200}),422,/audible speech/i);
await rejects('30 s duration admitted, silence rejected',wav({samples:480000}),422,/audible speech/i);
// The standalone service promises a JSON error even for its body-limit rejection.
await rejects('above 1 MB',Buffer.alloc(1_000_001),413);

const concurrent=await Promise.all([transcribe(audio),transcribe(audio)]);
assert.deepEqual(concurrent.map(result=>result.status).sort(),[200,429],
  `Exactly one recording must be admitted: ${JSON.stringify(concurrent.map(result=>result.body))}`);
assertTranscript(concurrent.find(result=>result.status===200));
assert.match(concurrent.find(result=>result.status===429).body.error,/busy/i);
let slowBody;
if(service){
  const cancellation=new AbortController();
  const watchdog=setTimeout(()=>cancellation.abort(),15000);
  let streamController;
  const body=new ReadableStream({
    start(controller){streamController=controller;controller.enqueue(Buffer.from('RIFF'));},
  });
  const pending=request('/api/speech/transcribe?language=en',{
    method:'POST',headers:{'Content-Type':'audio/wav'},body,duplex:'half',signal:cancellation.signal,
  });
  pending.catch(()=>{}); // Retain the rejection for await, without an unhandled interval.
  // Let the loopback server admit this deliberately unfinished upload. The
  // second request then proves the permit covers body reading, not only decode.
  await new Promise(resolve=>setTimeout(resolve,100));
  try{
    const blocked=await transcribe('not a WAV');
    assert.equal(blocked.status,429,JSON.stringify(blocked.body));assert.match(blocked.body.error,/busy/i);
    const timedOut=await pending;
    assert.equal(timedOut.status,408,JSON.stringify(timedOut.body));assert.match(timedOut.body.error,/body.*timed out/i);
    assert(timedOut.roundTripMs>=4500&&timedOut.roundTripMs<10000,
      `Unfinished upload must time out in about 5 s, observed ${timedOut.roundTripMs} ms`);
    slowBody={status:408,roundTripMs:timedOut.roundTripMs,concurrentStatus:blocked.status};
  }finally{
    clearTimeout(watchdog);
    cancellation.abort();
    try{streamController.close();}catch{/* Fetch may have already cancelled the upload stream. */}
    await pending.catch(()=>{});
  }
}
if(service)await health();

const metrics={
  localSpeech:'passed',service,host,measuredAt:new Date().toISOString(),status,
  ...(initialHealth?{health:initialHealth}:{}),
  audio:{path:audioPath,bytes:audio.length,synthesized},
  firstRequest,warmRequest,
  timingScope:service
    ?'First request is the first decoder run only when the service was freshly started; the service verifies and loads its model before health readiness. processingMs measures recognition; roundTripMs includes HTTP and response parsing.'
    :'First request is cold only when the host was freshly started; processingMs measures recognition including lazy model verification/loading; roundTripMs includes HTTP and response parsing.',
  rejected,concurrency:{admitted:1,rejected:1,status:429},
  ...(slowBody?{slowBody}:{}),
};
if(outputPath)await writeFile(outputPath,JSON.stringify(metrics,null,2)+'\n');
console.log(JSON.stringify(metrics,null,2));
