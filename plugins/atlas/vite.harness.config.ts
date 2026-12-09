import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react-swc';
import {readConfig} from './tools/config.mjs';
const host=readConfig().hostNodeModules;
export default defineConfig({root:'harness',plugins:[react()],resolve:{alias:{'@xyflow/react/dist/style.css':host+'/@xyflow/react/dist/style.css','react/jsx-runtime':host+'/react/jsx-runtime.js','react-dom/client':host+'/react-dom/client.js','react-dom':host+'/react-dom/index.js',react:host+'/react/index.js','@xyflow/react':host+'/@xyflow/react/dist/esm/index.js'}},build:{outDir:'../dist-harness',emptyOutDir:true,target:'esnext'}});
