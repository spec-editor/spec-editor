import {readConfig} from './config.mjs';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

// Restrict both lockfiles, including development and optional dependencies.
const allowed = new Set(['MIT', 'ISC', 'Apache-2.0', 'BSD-2-Clause', 'BSD-3-Clause', '0BSD', 'BSL-1.0', 'Zlib', 'Unlicense', 'CC0-1.0', 'Unicode-3.0', 'Unicode-DFS-2016', 'OLDAP-2.8']);
function permitted(expression) {
  const tokens = expression.replaceAll('/', ' OR ').match(/[()]|[A-Za-z0-9.+-]+/g) ?? [];
  let cursor = 0;
  function factor() {
    if (tokens[cursor] === '(') { cursor++; const value = or(); if (tokens[cursor++] !== ')') throw new Error('Unbalanced license expression'); return value; }
    let value = allowed.has(tokens[cursor++]);
    if (tokens[cursor] === 'WITH') { cursor++; value = tokens[cursor++] === 'LLVM-exception' && value; }
    return value;
  }
  function and() { let value = factor(); while (tokens[cursor] === 'AND') { cursor++; const next = factor(); value = value && next; } return value; }
  function or() { let value = and(); while (tokens[cursor] === 'OR') { cursor++; const next = and(); value = value || next; } return value; }
  const result = or();
  return cursor === tokens.length && result;
}
const lock = JSON.parse(fs.readFileSync('package-lock.json', 'utf8'));
const npm = Object.entries(lock.packages).filter(([name]) => name).map(([name, p]) => ({ ecosystem: 'npm', name: name.replace(/^.*node_modules\//, ''), version: p.version, license: p.license }));
const metadata = JSON.parse(execFileSync('cargo', ['metadata', '--format-version', '1', '--locked', '--all-features'], { encoding: 'utf8', maxBuffer: 10 * 1024 * 1024 }));
const rust = metadata.packages.filter(p => p.source).map(p => ({ ecosystem: 'Cargo', name: p.name, version: p.version, license: p.license }));
// The sys crate's Apache license describes the wrapper. Audit and preserve
// the bundled C engine's separate permissive OpenLDAP terms as well.
const lmdb = metadata.packages.find(p => p.name === 'lmdb-master-sys');
const native = [];
if (lmdb) {
  const upstream = fs.readFileSync(path.join(path.dirname(lmdb.manifest_path), 'lmdb/libraries/liblmdb/LICENSE'), 'utf8');
  const supplied = fs.readFileSync('../../crates/tracestorage/licenses/LMDB.txt', 'utf8');
  if (!upstream.includes('OpenLDAP Public License') || !upstream.includes('Version 2.8') || supplied.replaceAll('\r\n','\n') !== upstream.replaceAll('\r\n','\n')) throw new Error('Bundled LMDB license text changed or was not preserved');
  const code = fs.readFileSync(path.join(path.dirname(lmdb.manifest_path), 'lmdb/libraries/liblmdb/mdb.c'), 'utf8');
  const start = code.indexOf('/*\n * Copyright');
  const notice = code.slice(start, code.indexOf(' */',start)+3)+'\n';
  if (start < 0 || fs.readFileSync('../../crates/tracestorage/licenses/LMDB-COPYRIGHT.txt','utf8').replaceAll('\r\n','\n') !== notice.replaceAll('\r\n','\n')) throw new Error('Bundled LMDB copyright notice changed or was not preserved');
  native.push({ecosystem:'bundled native', name:'LMDB', version:`lmdb-master-sys ${lmdb.version} bundled source`, license:'OLDAP-2.8'});
}
const hostRuntimeRoot = readConfig().hostNodeModules;
const hostRuntime = ['react','react-dom','@xyflow/react'].flatMap(name => { const file = `${hostRuntimeRoot}/${name}/package.json`; if (!fs.existsSync(file)) return []; const p = JSON.parse(fs.readFileSync(file,'utf8')); return [{ecosystem:'host harness',name,version:p.version,license:p.license}]; });
const packages = [...npm, ...rust, ...native, ...hostRuntime].sort((a, b) => a.ecosystem.localeCompare(b.ecosystem) || a.name.localeCompare(b.name));
const rejected = packages.filter(p => !p.license || !permitted(p.license));
if (rejected.length) { console.error('Dependencies outside the permissive license policy:', rejected); process.exit(1); }
console.log(`Permissive license policy passed: ${npm.length} npm and ${rust.length} Cargo packages, plus ${hostRuntime.length} supplied host runtimes and ${native.length} bundled native engines, including optional/dev dependencies.`);
if (process.argv.includes('--write')) {
  const rows = packages.map(p => `| ${p.ecosystem} | ${p.name} | ${p.version} | ${p.license.replaceAll('|', '\\|')} |`).join('\n');
  fs.writeFileSync('THIRD_PARTY_NOTICES.md', `# Third-party dependency inventory\n\nGenerated from package-lock.json, Cargo.lock and installed host-runtime package metadata by \`npm run licenses -- --write\`. License metadata was checked against the project's permissive policy. Preserve upstream copyright and license texts when distributing packaged artifacts; this inventory does not replace those texts. The application uses system fonts and original CSS/notation primitives.\n\n| Ecosystem | Package | Version | License expression |\n| --- | --- | --- | --- |\n${rows}\n`);
}
