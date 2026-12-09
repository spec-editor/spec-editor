import {spawn} from 'node:child_process';
import {existsSync} from 'node:fs';
import {resolve} from 'node:path';
import {standaloneRoot,workspaceRoot} from './workspace.mjs';
if(!existsSync(standaloneRoot))throw new Error('This optional command requires the standalone directory from the full development checkout.');
const command=spawn('cargo',['run','-p','viz-host'],{stdio:'inherit',env:{...process.env,
  VIZ_PROJECT:process.env.VIZ_PROJECT??(existsSync(resolve(workspaceRoot,'aspects'))?workspaceRoot:resolve(workspaceRoot,'../spec-editor2')),
  VIZ_STATIC_DIR:process.env.VIZ_STATIC_DIR??resolve(standaloneRoot,'web/dist')}});
for(const signal of ['SIGINT','SIGTERM'])process.on(signal,()=>command.kill(signal));
command.on('exit',code=>process.exit(code??1));
