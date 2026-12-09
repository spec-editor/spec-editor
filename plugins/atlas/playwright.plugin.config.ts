import {defineConfig} from '@playwright/test';
import {readConfig} from './tools/config.mjs';
import {missingHarnessFiles} from './tools/harness-files.mjs';
const config=readConfig();
// @implements REQ-501 -- the fixture reports missing outputs before opening a browser.
export default defineConfig({testDir:'./tests/plugin',outputDir:'test-results-plugin',fullyParallel:false,workers:2,timeout:45000,use:{baseURL:config.harnessOrigin,trace:'retain-on-failure'},projects:[{name:'plugin-desktop',use:{browserName:'chromium',viewport:{width:1500,height:1000}}},{name:'plugin-touch',use:{browserName:'chromium',viewport:{width:1180,height:820},hasTouch:true,isMobile:true,deviceScaleFactor:2}}],webServer:missingHarnessFiles(config).length?undefined:{command:'node tools/serve-harness.mjs',url:config.harnessOrigin,reuseExistingServer:!process.env.CI,timeout:30000}});
