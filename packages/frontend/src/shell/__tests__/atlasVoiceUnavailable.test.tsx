// @vitest-environment jsdom
// Atlas voice locales use Vite's import.meta.glob; the Next build type-checks this file too.
/// <reference types="vite/client" />
/** @implements REQ-182 */
import {act} from 'react';
import {createRoot} from 'react-dom/client';
import {expect,test,vi} from 'vitest';
import type {Snapshot} from '../../../../../plugins/atlas/src/contracts';
import {preparedContext} from '../../../../../plugins/atlas/src/graph/prepared-context';
import {initialNavigation} from '../../../../../plugins/atlas/src/navigation/state';
import type {KnowledgeSource} from '../../../../../plugins/atlas/src/sources/knowledge-source';
import {KnowledgeSourceContext} from '../../../../../plugins/atlas/src/sources/source-context';
import {recordPcm} from '../../../../../plugins/atlas/src/voice/providers';
import {VoicePanel,type VoiceActions} from '../../../../../plugins/atlas/src/ui/VoicePanel';

vi.mock('../../../../../plugins/atlas/src/voice/providers',()=>({
  recordPcm:vi.fn(),
  localOutput:{stop:vi.fn(),speak:vi.fn()},
}));

test.each(['not ready','status request rejected'] as const)('unavailable speech provider (%s) disables the microphone without recording or console errors @atlas-voice-unavailable',async(availability)=>{
  vi.clearAllMocks();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true);
  vi.stubGlobal('navigator',Object.create(navigator,{permissions:{value:{
    query:vi.fn().mockResolvedValue({state:'granted',onchange:null}),
  }}}));
  const errors=vi.spyOn(console,'error');
  const status=vi.fn();
  if(availability==='not ready'){
    status.mockResolvedValue({engine:'Unavailable test provider',ready:false,model:null,maxSeconds:30});
  }else{
    status.mockRejectedValue(new Error('Speech provider is unreachable'));
  }
  const transcribe=vi.fn();
  const source={speech:{status,transcribe}} as unknown as KnowledgeSource;
  const snapshot={sourcePath:'/test',revision:'test',aspects:[],elements:[],relationships:[]} as unknown as Snapshot;
  const frame=initialNavigation.current;
  const actions:VoiceActions={back:vi.fn(),close:vi.fn(),scope:vi.fn(),reveal:vi.fn(),aspect:vi.fn(),representation:vi.fn(),lens:vi.fn(),investigate:vi.fn(),links:vi.fn(),prepare:vi.fn()};
  const container=document.createElement('div');
  document.body.append(container);
  const root=createRoot(container);
  try{
    await act(async()=>root.render(
      <KnowledgeSourceContext.Provider value={source}>
        <VoicePanel snapshot={snapshot} frame={frame} context={preparedContext(snapshot,frame)} actions={actions} disabled={false} input="" onInput={vi.fn()}/>
      </KnowledgeSourceContext.Provider>,
    ));
    expect(status).toHaveBeenCalledOnce();
    const mic=container.querySelector<HTMLButtonElement>('[data-testid="push-to-talk"]')!;
    mic.setPointerCapture=vi.fn();
    mic.hasPointerCapture=vi.fn().mockReturnValue(false);
    expect(mic.disabled).toBe(true);
    expect(mic.title).toBe('Voice input is not available on this server');
    await act(async()=>{
      mic.click();
      // Disabled buttons can still receive pointer events in a browser.
      mic.dispatchEvent(new MouseEvent('pointerdown',{bubbles:true,button:0}));
      mic.dispatchEvent(new MouseEvent('pointerup',{bubbles:true,button:0}));
      for(const key of ['Enter',' ']){
        mic.dispatchEvent(new KeyboardEvent('keydown',{bubbles:true,key}));
        mic.dispatchEvent(new KeyboardEvent('keyup',{bubbles:true,key}));
      }
    });
    expect(recordPcm).not.toHaveBeenCalled();
    expect(transcribe).not.toHaveBeenCalled();
    expect(container.querySelector('[data-testid="voice-panel"]')?.getAttribute('data-phase')).toBe('idle');
    act(()=>root.unmount());
    expect(errors).not.toHaveBeenCalled();
  }finally{
    if(container.hasChildNodes())act(()=>root.unmount());
    container.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  }
});

/** @implements CON-135 */
test.each(['prompt','denied'] as const)('microphone remains visible when permission is %s @atlas-discuss',async(permission)=>{
  vi.clearAllMocks();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true);
  vi.stubGlobal('navigator',Object.create(navigator,{permissions:{value:{
    query:vi.fn().mockResolvedValue({state:permission,onchange:null}),
  }}}));
  const source={speech:{status:vi.fn().mockResolvedValue({ready:true}),transcribe:vi.fn()}} as unknown as KnowledgeSource;
  const snapshot={sourcePath:'/test',revision:'test',aspects:[],elements:[],relationships:[]} as unknown as Snapshot;
  const frame=initialNavigation.current;
  const actions:VoiceActions={back:vi.fn(),close:vi.fn(),scope:vi.fn(),reveal:vi.fn(),aspect:vi.fn(),representation:vi.fn(),lens:vi.fn(),investigate:vi.fn(),links:vi.fn(),prepare:vi.fn()};
  const container=document.createElement('div');document.body.append(container);
  const root=createRoot(container);
  try{
    await act(async()=>root.render(<KnowledgeSourceContext.Provider value={source}>
      <VoicePanel snapshot={snapshot} frame={frame} context={preparedContext(snapshot,frame)} actions={actions} disabled={false} input="" onInput={vi.fn()}/>
    </KnowledgeSourceContext.Provider>));
    const mic=container.querySelector<HTMLButtonElement>('[data-testid="push-to-talk"]')!;
    expect(mic).not.toBeNull();
    expect(mic.getAttribute('aria-label')).toBe('Hold to talk');
    expect(mic.disabled).toBe(permission==='denied');
    expect(container.querySelector('[data-atlas-omnibox]')).not.toBeNull();
    expect(recordPcm).not.toHaveBeenCalled();
  }finally{
    act(()=>root.unmount());container.remove();vi.unstubAllGlobals();
  }
});
