import {crateRoot} from './workspace.mjs';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
for(const [source,copy] of [
  [crateRoot('viz-core')+'/profiles/software-waterfall-uml.json','profiles/software-waterfall-uml.json'],
  [crateRoot('viz-core')+'/fixtures/snapshot.example.json','docs/embedding/snapshot.example.json'],
  ...['coverage-sample','review-sample','scenario-context','scenario-investigation'].map(name=>[crateRoot('viz-core')+`/fixtures/prepared-views/${name}.json`,`fixtures/prepared-views/${name}.json`]),
])assert.deepEqual(JSON.parse(readFileSync(source,'utf8')),JSON.parse(readFileSync(copy,'utf8')),`${copy} drifted from portable core data`);
const schema=JSON.parse(readFileSync('docs/embedding/snapshot.schema.json','utf8'));
assert.equal(schema.$schema,'https://json-schema.org/draft/2020-12/schema');
assert.ok(schema.properties.snapshot['x-atlas-views']);
console.log('Portable core fixtures, profile, schema and hand-over example agree.');

assert.equal(schema.$id,'https://spec-editor.local/contracts/atlas/snapshot-v2');
const example=JSON.parse(readFileSync('docs/embedding/snapshot.example.json','utf8'));
assert.equal(example.schemaVersion,2);
assert.equal(example.snapshot.schemaVersion,1);
assert.deepEqual(example.elements.map(e=>e.id).sort(),example.snapshot.elements.map(e=>e.id).sort());
const keys=new Set(['operations','data_type','required','unique','table_name','change_request','primaryKey','foreignKey']);
for(const data of example.elements){for(const key of Object.keys(data))assert(['id','projection','codeLocations'].includes(key),'Full detail leaked into snapshot: '+key);for(const key of Object.keys(data.projection??{}))assert(keys.has(key),'Unexpected projection input: '+key);}
const patchSchema=JSON.parse(readFileSync('docs/embedding/patch.schema.json','utf8'));
assert.equal(patchSchema.$id,'https://spec-editor.local/contracts/atlas/patch-v2');
const ack=JSON.parse(readFileSync('docs/embedding/patch.example.json','utf8'));
assert.equal(ack.patch.schemaVersion,2);assert.equal(ack.patch.sourcePath,example.snapshot.sourcePath);
assert.notEqual(ack.basedOnRevision,ack.patch.revision);assert.equal(ack.patch.upsertedSummaries.length,1);
console.log('Lean snapshot v2 and incremental acknowledgement examples agree with generated contracts.');
