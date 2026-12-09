import {test,expect} from './fixtures';

for(const [mode,message] of [
  ['missing-xyflow','window.__specEditor.xyflow is missing: provide the full @xyflow/react module'],
  ['partial-xyflow','window.__specEditor.xyflow is incomplete (missing ReactFlow, ReactFlowProvider'],
  ['missing-api','window.__specEditor.api is missing: provide api.registerView(view)'],
])test(`built plugin explains ${mode} before evaluating runtime shims`,async({page})=>{
  const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto('/?hostGlobals='+mode);
  await expect(page.getByRole('alert')).toContainText(message);
  await expect(page.locator('.se-atlas')).toHaveCount(0);
  expect(errors).toEqual([]);
});
