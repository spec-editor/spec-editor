import {createHash} from 'node:crypto';
import {createReadStream,createWriteStream} from 'node:fs';
import {mkdir,readFile,rename,writeFile} from 'node:fs/promises';
import {Readable} from 'node:stream';
import {pipeline} from 'node:stream/promises';

// Multilingual base model, pinned independently of application dependencies.
const revision='5359861c739e955e79d9a303bcbc70fb988958b1';
const sha256='60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe';
const file='.local/models/ggml-base.bin';
const url=`https://huggingface.co/ggerganov/whisper.cpp/resolve/${revision}/ggml-base.bin`;
async function digest(path){const hash=createHash('sha256');for await(const chunk of createReadStream(path))hash.update(chunk);return hash.digest('hex');}
await mkdir('.local/models',{recursive:true});
let exists=false;try{exists=(await digest(file))===sha256;if(!exists)throw new Error(`Existing ${file} has an unexpected checksum. Choose another VIZ_WHISPER_MODEL or move that file explicitly.`);}catch(error){if(error.code!=='ENOENT')throw error;}
if(!exists){
  console.log('Downloading the multilingual Whisper base model (148 MB). Audio remains local.');
  const response=await fetch(url);if(!response.ok||!response.body)throw new Error(`Model download failed (${response.status})`);
  await pipeline(Readable.fromWeb(response.body),createWriteStream(file+'.part'));
  if(await digest(file+'.part')!==sha256)throw new Error('Model checksum mismatch. The partial file was not activated.');
  await rename(file+'.part',file);
}
await writeFile('.local/models/model.json',JSON.stringify({file:'ggml-base.bin',revision,sha256,url,license:'MIT',notice:'See docs/local-speech-model-LICENSE.txt'},null,2)+'\n');
await writeFile('.local/models/LICENSE.txt',await readFile('docs/local-speech-model-LICENSE.txt'));
console.log(`Local speech model verified: ${file}. No host restart needed.`);
