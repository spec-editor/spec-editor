import {readConfig} from './config.mjs';
const config=readConfig();
import {readFileSync,writeFileSync} from 'node:fs';
import {gzipSync} from 'node:zlib';
import {createHash} from 'node:crypto';
import {createServer} from 'vite';
const server=await createServer({server:{middlewareMode:true}});
try {
const {diffHostSnapshots}=await server.ssrLoadModule('/src/embedding/patch.ts');
const before=JSON.parse(readFileSync(config.snapshotPath,'utf8')),after=structuredClone(before);
after.snapshot.revision=createHash('sha256').update(before.snapshot.revision+':rename-ENT-001').digest('hex');
after.snapshot.elements.find(e=>e.id==='ENT-001').title+=' (renamed)';
const ack=diffHostSnapshots(before,after),bytes=Buffer.from(JSON.stringify(ack));
writeFileSync('docs/embedding/patch.example.json',JSON.stringify(ack,null,2)+'\n');
writeFileSync('docs/embedding/patch-metrics.json',JSON.stringify({measuredAt:new Date().toISOString(),operation:'Representative rename of ENT-001; 64-character revisions',rawBytes:bytes.length,gzipBytes:gzipSync(bytes).length,fullSnapshotBytes:Buffer.byteLength(JSON.stringify(before)),sourceRevision:before.snapshot.revision,environment:'Node '+process.version+'; frozen real model; compact UTF-8 JSON, gzip default level'},null,2)+'\n');
console.log({ackBytes:bytes.length,gzipBytes:gzipSync(bytes).length});

} finally {await server.close();}
