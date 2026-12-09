import { defineConfig } from 'vite';
import {scopedCss} from './tools/build/scoped-css';
import react from '@vitejs/plugin-react-swc';
import {readConfig} from './tools/config.mjs';
const config=readConfig();

export default defineConfig({
  plugins: [react()],
  css:{postcss:{plugins:[scopedCss()]}},
  server: { port:config.webPort, proxy: { '/api': config.hostOrigin } },
});

