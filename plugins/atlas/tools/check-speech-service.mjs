// Real-model lifecycle and sampled RSS check. Build viz-speech in release mode
// first; this tool never downloads models or starts a Spec Editor process.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {spawn, spawnSync, execFile} from 'node:child_process';
import {createHash} from 'node:crypto';
import {createWriteStream,statSync} from 'node:fs';
import {access, mkdir, readFile, stat, writeFile} from 'node:fs/promises';
import {createConnection} from 'node:net';
import {arch, cpus, platform, release, totalmem} from 'node:os';
import {dirname, resolve} from 'node:path';
import {createInterface} from 'node:readline';
import {promisify} from 'node:util';

// @implements REQ-501 -- absent native outputs skip; service failures still fail.
test('native speech service lifecycle',async t=>{
const execFileAsync=promisify(execFile);
const BASE_SHA256='60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe';
const SAMPLE_MS=100;
let audioPath,outputPath='.local/task4-speech-service-metrics.json';
let speechOutputPath='.local/task4-speech-metrics.json',logPath='.local/task4-speech-service.log';
for(let i=2;i<process.argv.length;i++){
  const argument=process.argv[i];
  if(['--output','--speech-output','--log'].includes(argument)){
    const value=process.argv[++i];assert(value,`${argument} requires a path.`);
    if(argument==='--output')outputPath=value;
    else if(argument==='--speech-output')speechOutputPath=value;
    else logPath=value;
  }else if(argument==='--help'){
    console.log('cargo build --release -p viz-speech\nnode tools/check-speech-service.mjs [command.wav] [--output lifecycle.json] [--speech-output recognition.json] [--log service.log]\nEnvironment: VIZ_SPEECH_BINARY, VIZ_WHISPER_MODEL, VIZ_WHISPER_MODEL_SHA256.\nDefaults: Cargo metadata target_directory/release/viz-speech and the separately provisioned .local/models/ggml-base.bin.\nThe model is never downloaded. A PCM WAV is required outside macOS.');
    process.exit(0);
  }else{
    assert(!argument.startsWith('-'),`Unknown argument: ${argument}`);
    assert(!audioPath,'Provide only one PCM WAV path.');audioPath=argument;
  }
}
assert(['darwin','linux'].includes(process.platform),'RSS measurements require ps on macOS or Linux.');
let binary=process.env.VIZ_SPEECH_BINARY;
if(!binary){
  const cargo=spawnSync('cargo',['--version']);
  if(cargo.error?.code==='ENOENT'){t.skip('Missing cargo, needed to locate/build the native viz-speech output');return;}
  if(cargo.error)throw cargo.error;
  assert.equal(cargo.status,0,'cargo --version failed');
  const {targetDirectory}=await import('./workspace.mjs');
  binary=targetDirectory+'/release/viz-speech';
}
binary=resolve(binary);
const model=resolve(process.env.VIZ_WHISPER_MODEL??'.local/models/ggml-base.bin');
const sha256=process.env.VIZ_WHISPER_MODEL_SHA256??BASE_SHA256;
const missing=[binary,model].filter(path=>{try{return !statSync(path).isFile();}catch(error){if(error.code==='ENOENT'||error.code==='ENOTDIR')return true;throw error;}});
if(missing.length){t.skip('Missing native speech inputs: '+missing.join(', ')+'; build viz-speech in release mode and provision the model');return;}
await access(binary);await access(model);
for(const path of [outputPath,speechOutputPath,logPath])await mkdir(dirname(resolve(path)),{recursive:true});
const log=createWriteStream(logPath,{flags:'w'});
const ownedServices=new Set();
function record(label,value){log.write(`[${new Date().toISOString()}] ${label}: ${value}\n`);}
const sleep=milliseconds=>new Promise(resolve=>setTimeout(resolve,milliseconds));
function deadline(promise,milliseconds,label){
  let timer;
  return Promise.race([promise,new Promise((_,reject)=>{
    timer=setTimeout(()=>reject(new Error(`${label} exceeded ${milliseconds} ms`)),milliseconds);
  })]).finally(()=>clearTimeout(timer));
}

async function rss(pid){
  const {stdout}=await execFileAsync('ps',['-o','rss=','-p',String(pid)],{timeout:1000});
  const value=Number(stdout.trim());
  assert(Number.isFinite(value)&&value>0,`Invalid RSS for pid ${pid}: ${stdout}`);
  return value;
}
function sampler(state){
  let busy=false;
  const samples=[];
  async function sample(){
    if(busy||state.exit)return;
    busy=true;
    try{samples.push({elapsedMs:performance.now()-state.started,rssKiB:await rss(state.child.pid)});}
    catch(error){if(!state.exit)record(`${state.label} RSS sample skipped`,error.message);}
    finally{busy=false;}
  }
  const timer=setInterval(()=>void sample(),SAMPLE_MS);
  void sample();
  return {
    sample,
    stop(){clearInterval(timer);},
    result(){return {sampleCount:samples.length,maximumRssKiB:Math.max(0,...samples.map(sample=>sample.rssKiB))};},
  };
}

async function startService(label){
  const started=performance.now();
  const child=spawn(binary,['--port','0','--model',model,'--model-sha256',sha256],{stdio:['ignore','pipe','pipe']});
  const state={label,child,started,exit:null};
  ownedServices.add(state);
  state.exited=new Promise(resolve=>child.once('exit',(code,signal)=>{
    state.exit={code,signal};record(`${label} exit`,JSON.stringify(state.exit));resolve(state.exit);
  }));
  const lines=createInterface({input:child.stdout});
  const ready=new Promise((resolve,reject)=>{
    child.once('error',reject);
    child.once('exit',(code,signal)=>reject(new Error(`${label} exited before readiness (${code??signal}); see ${logPath}`)));
    lines.on('line',line=>{
      record(`${label} stdout`,line);
      try{
        const message=JSON.parse(line);
        if(message.service==='viz-speech'&&message.status==='ready')resolve(message);
      }catch{/* Native diagnostics need not be JSON. */}
    });
  });
  child.stderr.on('data',chunk=>record(`${label} stderr`,chunk.toString().trimEnd()));
  state.sampler=sampler(state);
  const message=await deadline(ready,30_000,`${label} startup`);
  state.startupMs=performance.now()-started;
  const url=new URL(message.url);
  assert.equal(url.protocol,'http:');assert.equal(url.hostname,'127.0.0.1');
  assert(Number(url.port)>0);assert.equal(url.username,'');assert.equal(url.password,'');
  state.url=url.origin;
  state.readyRssKiB=await rss(child.pid);
  const response=await fetch(state.url+'/health',{
    headers:{Origin:'https://untrusted.invalid'},signal:AbortSignal.timeout(2000),
  });
  assert.equal(response.status,200);
  assert.equal(response.headers.get('access-control-allow-origin'),null,'The service must not enable page CORS.');
  const health=await response.json();
  assert.equal(health.status,'ok');assert.equal(health.service,'viz-speech');
  const preflight=await fetch(state.url+'/api/speech/transcribe',{
    method:'OPTIONS',headers:{Origin:'https://untrusted.invalid','Access-Control-Request-Method':'POST'},
    signal:AbortSignal.timeout(2000),
  });
  assert.equal(preflight.headers.get('access-control-allow-origin'),null,'No browser preflight CORS grant.');
  state.health=health;
  return state;
}

async function assertPortClosed(url){
  const address=new URL(url);
  await new Promise((resolve,reject)=>{
    const socket=createConnection({host:address.hostname,port:Number(address.port)});
    socket.setTimeout(1000);
    socket.once('connect',()=>{socket.destroy();reject(new Error(`Service port remains open: ${url}`));});
    socket.once('timeout',()=>{socket.destroy();reject(new Error(`Port closure check timed out: ${url}`));});
    socket.once('error',error=>{
      socket.destroy();
      if(error.code==='ECONNREFUSED')resolve();else reject(error);
    });
  });
}

async function stopService(state,limit=5000){
  assert(!state.exit,`${state.label} exited before SIGTERM`);
  const started=performance.now();
  assert(state.child.kill('SIGTERM'),`Could not send SIGTERM to ${state.label}`);
  const exit=await deadline(state.exited,limit,`${state.label} SIGTERM shutdown`);
  const shutdownMs=performance.now()-started;
  state.sampler.stop();
  assert.deepEqual(exit,{code:0,signal:null},`${state.label} must handle SIGTERM and exit successfully`);
  await assertPortClosed(state.url);
  return {shutdownMs,exitCode:exit.code,exitSignal:exit.signal,portClosed:true};
}

async function checkRecognition(state){
  const args=['tools/check-local-speech.mjs'];
  if(audioPath)args.push(audioPath);
  args.push('--service','--output',speechOutputPath);
  const child=spawn(process.execPath,args,{env:{...process.env,VIZ_URL:state.url},stdio:['ignore','pipe','pipe']});
  child.stdout.on('data',chunk=>record('recognition checker stdout',chunk.toString().trimEnd()));
  child.stderr.on('data',chunk=>record('recognition checker stderr',chunk.toString().trimEnd()));
  try{
    const exit=await deadline(new Promise((resolve,reject)=>{
      child.once('error',reject);child.once('exit',(code,signal)=>resolve({code,signal}));
    }),120_000,'real-model recognition check');
    assert.deepEqual(exit,{code:0,signal:null},`Real-model check failed; see ${logPath}`);
  }finally{
    if(child.exitCode===null&&child.signalCode===null)child.kill('SIGTERM');
  }
  const metrics=JSON.parse(await readFile(speechOutputPath,'utf8'));
  assert.equal(metrics.localSpeech,'passed');assert.equal(metrics.service,true);
  assert.equal(metrics.host,state.url);
  return metrics;
}

function repeatAsThirtySecondWav(source){
  assert.equal(source.toString('ascii',0,4),'RIFF');assert.equal(source.toString('ascii',8,12),'WAVE');
  let pcm,format;
  for(let offset=12;offset+8<=source.length;){
    const name=source.toString('ascii',offset,offset+4),size=source.readUInt32LE(offset+4);
    assert(offset+8+size<=source.length,`Truncated WAV ${name} chunk`);
    if(name==='fmt ')format=source.subarray(offset+8,offset+8+size);
    if(name==='data')pcm=source.subarray(offset+8,offset+8+size);
    offset+=8+size+(size%2);
  }
  assert(format&&format.length>=16&&pcm&&pcm.length>=2,'PCM WAV must contain format and data chunks.');
  assert.equal(format.readUInt16LE(0),1,'Expected integer PCM');assert.equal(format.readUInt16LE(2),1);
  assert.equal(format.readUInt32LE(4),16_000);assert.equal(format.readUInt16LE(14),16);
  assert.equal(pcm.length%2,0);
  const wav=Buffer.alloc(44+30*16_000*2);
  wav.write('RIFF',0);wav.writeUInt32LE(wav.length-8,4);wav.write('WAVEfmt ',8);
  wav.writeUInt32LE(16,16);format.copy(wav,20,0,16);
  wav.write('data',36);wav.writeUInt32LE(wav.length-44,40);
  for(let offset=44;offset<wav.length;offset+=pcm.length)pcm.copy(wav,offset,0,Math.min(pcm.length,wav.length-offset));
  return wav;
}

async function checkActiveShutdown(state,audio){
  const started=performance.now();
  let settled=false;
  const recording=fetch(state.url+'/api/speech/transcribe?language=en',{
    method:'POST',headers:{'Content-Type':'audio/wav'},body:audio,signal:AbortSignal.timeout(35_000),
  }).then(async response=>({status:response.status,body:await response.json()}))
    .catch(error=>({transportError:error.message,errorName:error.name}))
    .finally(()=>{settled=true;});
  let admitted=false;
  for(let attempt=0;attempt<50&&!settled;attempt++){
    await sleep(10);
    const response=await fetch(state.url+'/api/speech/transcribe?language=en',{
      method:'POST',headers:{'Content-Type':'audio/wav'},body:'not a WAV',signal:AbortSignal.timeout(2000),
    });
    const body=await response.json();
    if(response.status===429){assert.match(body.error,/busy/i);admitted=true;break;}
    assert.equal(response.status,422,JSON.stringify(body));
  }
  assert(admitted&&!settled,'Could not observe the real 30 s recording active before SIGTERM.');
  const activeRssKiB=await rss(state.child.pid);
  const shutdown=await stopService(state);
  const result=await deadline(recording,5000,'cancelled recording response');
  if(result.status!==undefined){
    assert.equal(result.status,422,JSON.stringify(result));
    assert.match(result.body.error,/stopp|cancel/i);
  }else{
    assert(result.transportError,'Expected cancelled response or transport closure');
    assert.notEqual(result.errorName,'TimeoutError','The HTTP client timeout does not prove service cancellation.');
  }
  return {
    audioSeconds:30,audioBytes:audio.length,concurrentStatus:429,activeRssKiB,
    elapsedMs:performance.now()-started,response:result,shutdown,
  };
}

try{
  const idle=await startService('recognition-and-idle-shutdown');
  const speech=await checkRecognition(idle);
  const idleRssKiB=await rss(idle.child.pid);
  const idleShutdown=await stopService(idle);
  const active=await startService('active-decode-shutdown');
  const repeated=repeatAsThirtySecondWav(await readFile(speech.audio.path));
  const activeCheck=await checkActiveShutdown(active,repeated);
  const binaryStat=await stat(binary);
  const metrics={
    localSpeechService:'passed',measuredAt:new Date().toISOString(),
    machine:{platform:platform(),release:release(),architecture:arch(),cpu:cpus()[0]?.model,logicalCpus:cpus().length,totalMemoryBytes:totalmem(),node:process.version},
    binary:{path:binary,bytes:binaryStat.size,sha256:createHash('sha256').update(await readFile(binary)).digest('hex'),build:'release'},
    model:{path:model,sha256:sha256.toLowerCase()},speechMetricsPath:resolve(speechOutputPath),logPath:resolve(logPath),
    memoryMeasurement:{unit:'KiB',method:'ps -o rss= -p <owned service pid>',sampleIntervalMs:SAMPLE_MS,
      limitation:'Sampled resident process memory, including model and decoder; maximum is an observed sample, not a guaranteed peak. ps scheduling and sampling add overhead.'},
    recognitionAndIdleShutdown:{startupMs:idle.startupMs,readyRssKiB:idle.readyRssKiB,idleRssKiB,...idle.sampler.result(),health:idle.health,shutdown:idleShutdown},
    activeDecodeShutdown:{startupMs:active.startupMs,readyRssKiB:active.readyRssKiB,...active.sampler.result(),...activeCheck},
    timingScope:'Startup includes checksum verification and CPU model loading before readiness. Recognition timings are recorded separately by check-local-speech.mjs. SIGTERM timings end at successful process exit; each service port is then verified closed.',
  };
  await writeFile(outputPath,JSON.stringify(metrics,null,2)+'\n');
  console.log(JSON.stringify(metrics,null,2));
}finally{
  for(const state of ownedServices){
    state.sampler?.stop();
    if(!state.exit){
      state.child.kill('SIGTERM');
      try{
        await deadline(state.exited,5000,`${state.label} cleanup`);
      }catch(error){
        console.error(error.message);
        // A shutdown regression must fail the check without leaving its own
        // child behind. This fallback never targets an external service.
        state.child.kill('SIGKILL');
        await deadline(state.exited,2000,`${state.label} forced cleanup`);
      }
    }
  }
  await new Promise(resolve=>log.end(resolve));
}
});
