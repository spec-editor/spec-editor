import {createServer} from 'node:http';
import {createReadStream,existsSync} from 'node:fs';
import {resolve,extname,sep} from 'node:path';
import {readConfig} from './config.mjs';
import {checkHarnessFiles} from './harness-files.mjs';
const config=readConfig();
checkHarnessFiles(config);
function serve(port,folder,isHarness){const root=resolve(folder);return createServer((request,response)=>{
  const pathname=decodeURIComponent(new URL(request.url,'http://localhost').pathname);
  if(!isHarness)response.setHeader('Access-Control-Allow-Origin',config.harnessOrigin);
  if(isHarness&&pathname==='/harness-config.json'){
    response.setHeader('Content-Type','application/json');response.setHeader('Cache-Control','no-store');
    response.end(JSON.stringify({pluginOrigin:config.pluginOrigin}));return;
  }
  let file=resolve(root,'.'+(pathname==='/'?'/index.html':pathname));
  if(isHarness&&pathname==='/snapshot.json')file=config.snapshotPath;
  else if(isHarness&&pathname==='/details.json')file=config.detailsPath;
  else if(!file.startsWith(root+sep)){response.writeHead(403).end();return;}
  if(!existsSync(file)){response.writeHead(404).end();return;}
  const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.json':'application/json','.wasm':'application/octet-stream'};
  response.setHeader('Content-Type',types[extname(file)]??'application/octet-stream');response.setHeader('Cache-Control','no-store');
  createReadStream(file).on('error',()=>response.destroy()).pipe(response);
}).listen(port,'127.0.0.1',()=>console.log('Harness '+port+' → '+folder));}
const servers=[serve(config.harnessPort,'dist-harness',true),serve(config.pluginPort,'dist-plugin',false)];
for(const signal of ['SIGTERM','SIGINT'])process.on(signal,()=>{for(const server of servers)server.close();});
