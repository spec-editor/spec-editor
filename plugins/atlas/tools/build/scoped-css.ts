import type {Plugin} from 'postcss';
import {hostColor} from '../../src/embedding/palette';
// Namespace every application selector; keyframes and third-party flow CSS are
// deliberately excluded. The plugin never emits selectors for the host page.
export function scopedCss():Plugin{return {Declaration(declaration){
  const file=declaration.source?.input.file??'';
  if(declaration.value.includes('--atlas-host-'))return;
  if(!file.includes('/src/')||file.endsWith('/standalone.css')||file.endsWith('/host-chrome.css'))return;
  // Keep existing palette behavior for self-contained Atlas. Host mode defines
  // every semantic override, including fallbacks nested in existing variables.
  const colors:Record<string,string>={'#fff':'--atlas-surface','#ffffff':'--atlas-surface','#f7fafc':'--atlas-background','#223c4b':'--atlas-text','#294858':'--atlas-text','#244553':'--atlas-text','#dfe7ec':'--atlas-border'};
  const background=declaration.prop.startsWith('background');
  if(!file.endsWith('/embedding.css')&&!declaration.value.includes('var(--atlas-')){
    declaration.value=declaration.value.replace(/#(?:ffffff|f7fafc|223c4b|294858|244553|dfe7ec|fff)(?![0-9a-f])/gi,color=>!background&&['#fff','#ffffff'].includes(color.toLowerCase())?color:`var(${colors[color.toLowerCase()]},${color})`);
    if(background)declaration.value=declaration.value.replace(/\bwhite\b/g,'var(--atlas-surface,#fff)');
  }
  declaration.value=declaration.value.replace(/#[\da-f]{3,8}\b|\b(?:white|black)\b/gi,color=>hostColor(color,declaration.prop));
},postcssPlugin:'atlas-scoped-css',Rule(rule){
  if(rule.source?.input.file?.endsWith('/standalone.css')||!rule.source?.input.file?.includes('/src/')||rule.parent?.type==='atrule'&&/keyframes/.test(rule.parent.name))return;
  rule.selectors=rule.selectors.map(selector=>selector.startsWith('.se-atlas')?selector:selector.trim()===':root'||selector.trim()==='body'?'.se-atlas':'.se-atlas '+selector);
}};}
