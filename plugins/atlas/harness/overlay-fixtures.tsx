import {useEffect,useMemo,useState} from 'react';
import type {DiagramOverlay,DiagramOverlayProps,OverlayVisual} from '../src/embedding/overlays';
// Three hand-built Cycle-shaped hooks. No paid plugin code/data is executed.
function useSwarm({model}:DiagramOverlayProps){
  const [enabled,setEnabled]=useState(false);
  useEffect(()=>{const harness=(window as any).__atlasHarness;if(harness)harness.metrics.overlayModel=model;},[model]);
  const visuals=useMemo(()=>enabled?new Map<string,OverlayVisual>([['ENT-001',{ringColor:'#245da5',label:'● agent alpha'}],['ENT-002',{ringColor:'#245da5',label:'● agent beta'}],['FIE-001',{ringColor:'#245da5',label:'● field agent'}]]):undefined,[enabled]);
  const toolbar=useMemo(()=><button aria-pressed={enabled} onClick={()=>setEnabled(value=>!value)}>Swarm fixture</button>,[enabled]);
  return useMemo(()=>({visuals,toolbar}),[visuals,toolbar]);
}
function useChanges({selectedId,onSelect}:DiagramOverlayProps){
  const [enabled,setEnabled]=useState(false);
  const visuals=useMemo(()=>enabled?new Map<string,OverlayVisual>([['ENT-001',{ringColor:'#b45a16',ringDashed:true,label:'○ code',sourceId:'code'}]]):undefined,[enabled]);
  const toolbar=useMemo(()=><button aria-pressed={enabled} onClick={()=>setEnabled(value=>!value)}>Changes fixture</button>,[enabled]);
  const inspector=useMemo(()=>enabled&&selectedId?<section aria-label="Changes fixture inspector"><h3>Changes for {selectedId}</h3><button onClick={()=>onSelect('ENT-002')}>Open related ENT-002</button></section>:undefined,[enabled,selectedId,onSelect]);
  return useMemo(()=>({visuals,toolbar,inspector}),[visuals,toolbar,inspector]);
}
function useBreakpoints(){
  const [enabled,setEnabled]=useState(false);
  const visuals=useMemo(()=>enabled?new Map<string,OverlayVisual>([['ENT-001',{badge:'🐞 2',badgeTip:'2 breakpoints'}],['ENT-002',{badge:'🐞 3',badgeTip:'3 breakpoints'}],['FIE-001',{badge:'🐞 4',badgeTip:'4 field breakpoints'}]]):undefined,[enabled]);
  const toolbar=useMemo(()=><button aria-pressed={enabled} onClick={()=>setEnabled(value=>!value)}>Breakpoints fixture</button>,[enabled]);
  return useMemo(()=>({visuals,toolbar}),[visuals,toolbar]);
}
export const overlayFixtures:DiagramOverlay[]=[{id:'swarm',useDiagramOverlay:useSwarm},{id:'changes',useDiagramOverlay:useChanges},{id:'breakpoints',useDiagramOverlay:useBreakpoints}];
