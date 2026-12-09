import {expect,test} from './fixtures';
import russian from '../../src/voice/locales/ru';

test('active locale drives element navigation, views, closing and contextual follow-up choices',async({page})=>{
  await page.goto('/?noSpeech');await expect(page.getByTestId('aspect-data_entities')).toBeVisible({timeout:30000});
  const panel=page.getByTestId('voice-panel'),inspector=page.getByRole('complementary',{name:'Selection inspector'});
  await panel.getByRole('button',{name:'Conversation',exact:false}).click();
  await page.getByLabel('Speech language',{exact:true}).selectOption(russian.id);
  async function run(text:string){await page.getByLabel('Command or transcript',{exact:true}).fill(text);await panel.getByRole('button',{name:'Run',exact:true}).click();await expect(panel).toHaveAttribute('data-phase','idle');}
  const example=(kind:string)=>russian.examples.find(item=>item.command.kind===kind)!.utterance;
  await run(example('aspect'));await expect(page.getByTestId('er-toolbar')).toBeVisible();
  await run(example('element'));await expect(inspector.locator('.selected-id')).toHaveText('DSC-007');
  await run(example('summary'));await expect(page.getByTestId('voice-message')).toContainText('DSC-007');
  await run(example('close'));await expect(inspector).toBeHidden();
  await run('Explain missing test evidence');await expect(page.getByTestId('voice-followups')).toContainText('Load scenario demo');
  // The embedded harness supplies no prepared catalog. The localized choice
  // executes the demo command and must retain that explicit capability limit
  // after the transcript of the last recorded turn.
  await run(russian.confirmationExamples[0]);await expect(page.getByTestId('voice-message')).toContainText('Demo is unavailable for this project.');
  await run(russian.examples.find(item=>item.command.kind==='representation'&&item.command.value==='priority')!.utterance);
  await expect(page.getByTestId('voice-message')).toContainText('priority needs a prepared answer for this context');
  await expect(page.getByTestId('canvas')).toBeVisible();
});
