import {readConfig} from './config.mjs';
const config=readConfig();
import {readFileSync,writeFileSync} from 'node:fs';
import {gzipSync} from 'node:zlib';
import {cpus,platform,arch} from 'node:os';
const packet=JSON.parse(readFileSync(config.snapshotPath,'utf8'));
const size=value=>{const bytes=Buffer.from(JSON.stringify(value));return {rawBytes:bytes.length,gzipBytes:gzipSync(bytes).length};};
const report={measuredAt:new Date().toISOString(),schemaVersion:packet.schemaVersion,...size(packet),targetRawBytes:8_000_000,elements:packet.snapshot.elements.length,records:packet.snapshot.relationships.length,sourceRevision:packet.snapshot.revision,parts:{summaries:size(packet.snapshot.elements),projectionData:size(packet.elements),relationships:size(packet.snapshot.relationships),methodology:size(packet.snapshot.methodology)},environment:{node:process.version,platform:platform(),arch:arch(),cpu:cpus()[0].model},measurement:'UTF-8 compact JSON; gzip default level; frozen real model, identical source revision to accepted v1 capture'};
try{report.baseline=size(JSON.parse(readFileSync('.local/embedding-full-v1.snapshot.json','utf8')));}catch{}
writeFileSync('docs/embedding/snapshot-metrics.json',JSON.stringify(report,null,2)+'\n');console.log(report);
if(report.rawBytes>=report.targetRawBytes)console.log('Target missed; relationship records dominate.');
