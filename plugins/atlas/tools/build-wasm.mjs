import {targetDirectory} from './workspace.mjs';
import {resolve} from 'node:path';
import {execFileSync} from 'node:child_process';
import {mkdirSync,existsSync,readFileSync,writeFileSync} from 'node:fs';
const binary=process.env.VIZ_WASM_BINDGEN??(existsSync('.local/wasm-bindgen/wasm-bindgen')?'.local/wasm-bindgen/wasm-bindgen':'wasm-bindgen');
const version=execFileSync(binary,['--version'],{encoding:'utf8'}).trim();
if(version!=='wasm-bindgen 0.2.129')throw new Error('Build requires wasm-bindgen-cli 0.2.129; install the pinned CLI or set VIZ_WASM_BINDGEN');
mkdirSync('.local/wasm',{recursive:true});
execFileSync('cargo',['build','-p','viz-core','--release','--target','wasm32-unknown-unknown','--features','wasm-bindgen'],{stdio:'inherit'});
execFileSync(binary,[resolve(targetDirectory,'wasm32-unknown-unknown/release/viz_core.wasm'),'--target','web','--out-dir','.local/wasm','--out-name','viz_core'],{stdio:'inherit'});

// Atlas always supplies fetched bytes. Remove bindgen's unused default URL so
// Vite library mode cannot inline a second base64 copy of the WASM binary.
const glue='.local/wasm/viz_core.js';
writeFileSync(glue,readFileSync(glue,'utf8').replace("module_or_path = new URL('viz_core_bg.wasm', import.meta.url);","throw new Error('Pass the WASM bytes explicitly');"));
