import {test as base} from '@playwright/test';
import {readConfig} from '../../tools/config.mjs';
import {missingHarnessFiles} from '../../tools/harness-files.mjs';

/** @implements REQ-501 -- skip only absent inputs, before page/browser fixtures. */
export const test=base.extend<{harnessInputs:void}>({
  harnessInputs:[async({},use,testInfo)=>{
    const missing=missingHarnessFiles(readConfig());
    testInfo.skip(missing.length>0,'Missing Atlas harness inputs: '+missing.join(', ')+'; run npm run build:plugin and npm run build:harness and provide VIZ_SNAPSHOT_PATH/VIZ_DETAILS_PATH');
    await use();
  },{auto:true}],
});
export {expect,type Page} from '@playwright/test';
