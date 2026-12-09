import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {defineConfig} from 'vitest/config';

// Bound CPU contention with browser suites; keep the routing timeout unchanged.
// Test paths are matched from the repository root, so an acceptance filter such
// as plugins/atlas/src/renderers/uml-subsystem.test.tsx selects the file whether
// the run starts at the root, in packages/frontend or here.
// @implements REQ-382
const repoRoot=fileURLToPath(new URL('../..',import.meta.url));
export default defineConfig({test:{dir:repoRoot,include:['plugins/atlas/src/**/*.test.{ts,tsx}'],maxWorkers:2,css:false},resolve:{alias:{'@':path.resolve(repoRoot,'packages/frontend/src')}},server:{fs:{strict:false}}});
