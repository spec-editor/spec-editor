import {readConfig} from './config.mjs';
const config=readConfig();
// Exercises real browser capture/worklet/WAV + real local Rust recognition.
// Chromium receives an explicit fake microphone file, never a physical device.
import assert from 'node:assert/strict';
import {resolve} from 'node:path';
import {chromium,expect} from '@playwright/test';
assert(process.argv[2],'Provide a PCM WAV saying “Show priorities”.');
const browser=await chromium.launch({args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream',`--use-file-for-fake-audio-capture=${resolve(process.argv[2])}%noloop`]});
try{
  const page=await browser.newPage({baseURL:process.env.VIZ_URL??config.hostOrigin,viewport:{width:1500,height:1000}});
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto('/');await page.getByTestId('aspect-implementation').waitFor();
  await page.getByLabel('Command or transcript',{exact:true}).fill('load scenario demo');await page.getByTestId('voice-panel').getByRole('button',{name:'Run',exact:true}).click();await page.getByTestId('trace-workspace').waitFor();
  const mic=page.getByTestId('push-to-talk');await mic.focus();await page.keyboard.down('Space');
  await expect(page.getByTestId('voice-panel')).toHaveAttribute('data-phase','recording');await page.waitForTimeout(2000);await page.keyboard.up('Space');
  await expect(page.getByTestId('voice-panel')).toHaveAttribute('data-phase','idle',{timeout:30000});
  const transcript=await page.getByLabel('Command or transcript',{exact:true}).inputValue();assert.match(transcript,/show priorities/i);
  await expect(page.getByTestId('work-workspace')).toBeVisible();await expect(page.getByRole('group',{name:'Representation'}).getByRole('button',{name:'Priorities',exact:true})).toHaveAttribute('aria-pressed','true');
  assert.deepEqual(errors,[]);console.log(JSON.stringify({browserCapture:'passed',transcript,localRecognition:'passed',navigation:'priorities',physicalMicrophone:false}));
}finally{await browser.close();}
