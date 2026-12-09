import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react-swc';
import {resolve} from 'node:path';
import {copyFileSync,cpSync,existsSync,writeFileSync} from 'node:fs';
import {scopedCss} from './tools/build/scoped-css';
import {buildProvenance} from './tools/build/provenance.mjs';
const provenance=buildProvenance();
export default defineConfig({
  define:{__ATLAS_BUILD_INFO__:JSON.stringify(provenance)},
  base:'./',plugins:[react(),{name:'atlas-runtime-assets',generateBundle(_options,bundle){for(const output of Object.values(bundle))if(output.type==='chunk')for(const id of Object.keys(output.modules))if(/node_modules\/(?:react|react-dom|@xyflow\/react|@xyflow\/system)\//.test(id))throw new Error('Plugin bundled a host runtime: '+id);},closeBundle(){
    const current=buildProvenance();
    if(current.sourceCommit!==provenance.sourceCommit||current.dirty!==provenance.dirty)throw new Error('Atlas revision or working tree changed during the build; rebuild the plugin');
    copyFileSync('.local/wasm/viz_core_bg.wasm','dist-plugin/viz_core_bg.wasm');
    if(existsSync('.local/browser-speech'))cpSync('.local/browser-speech','dist-plugin/speech',{recursive:true,filter:path=>!path.endsWith('.aiff')&&!path.endsWith('.wav')});
    writeFileSync('dist-plugin/manifest.json',JSON.stringify({name:'atlas',version:'0.2.0',entry:'atlas.js',styles:['atlas.css'],...provenance},null,2)+'\n');
  }}],
  css:{postcss:{plugins:[scopedCss()]}},
  resolve:{alias:{'react/jsx-runtime':resolve('src/plugin/shims/jsx-runtime.ts'),'react-dom/client':resolve('src/plugin/shims/react-dom.ts'),'react-dom':resolve('src/plugin/shims/react-dom.ts'),react:resolve('src/plugin/shims/react.ts'),'@xyflow/react':resolve('src/plugin/shims/xyflow.ts')}},
  worker:{format:'es',rollupOptions:{output:{entryFileNames:'[name].js',chunkFileNames:'[name].js',assetFileNames:'[name][extname]'}}},
  build:{minify:'esbuild',outDir:'dist-plugin',lib:{entry:resolve('src/plugin/index.tsx'),formats:['es'],fileName:()=> 'atlas.js',cssFileName:'atlas'},rollupOptions:{output:{inlineDynamicImports:true,assetFileNames:'[name][extname]'}}},
});
