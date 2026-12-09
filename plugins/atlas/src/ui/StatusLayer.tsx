import {useEffect,useState,type RefObject} from 'react';
import {lifecycleStatuses,lightStatusColors,darkStatusColors,statusColor} from '../atlas/status';

export function useStatusPalette(ref:RefObject<HTMLElement|null>){
  const [palette,setPalette]=useState(lightStatusColors);
  useEffect(()=>{
    const root=ref.current?.closest<HTMLElement>('.se-atlas');if(!root)return;
    const update=()=>{
      const fallback=root.dataset.theme==='dark'?darkStatusColors:lightStatusColors;
      const probe=document.createElement('span');probe.hidden=true;root.append(probe);
      probe.style.backgroundColor='var(--atlas-surface)';const background=getComputedStyle(probe).backgroundColor;
      const host:Record<string,string>={draft:'--status-warn',reviewed:'--status-info',confirmed:'--status-ok',blocked:'--status-fail',deprecated:'--text-muted',other:'--text-muted'};
      const next:Record<string,string>={};
      for(const status of [...lifecycleStatuses,'other']){
        // Host chrome: keep the token reference so the browser resolves it at paint time and follows host theme changes.
        if(root.dataset.chrome==='host'){next[status]=`var(${host[status]})`;continue;}
        probe.style.color=`var(--se-atlas-status-${status},var(${host[status]},${fallback[status]}))`;next[status]=statusColor(getComputedStyle(probe).color,background);
      }
      probe.remove();setPalette(previous=>JSON.stringify(previous)===JSON.stringify(next)?previous:next);
    };
    update();const observer=new MutationObserver(update),config={attributes:true,attributeFilter:['data-theme','class','style']};observer.observe(root,config);observer.observe(document.documentElement,config);
    return()=>observer.disconnect();
  },[ref]);
  return palette;
}
export function StatusLegend({counts,palette}:{counts:Map<string,number>;palette:Record<string,string>}){
  const keys=[...lifecycleStatuses,...[...counts.keys()].filter(status=>!lifecycleStatuses.includes(status as typeof lifecycleStatuses[number]))];
  return <div className="atlas-status-legend" aria-label="Lifecycle status legend" data-testid="status-legend">{keys.map(status=><span key={status} data-status={status}><i style={{background:palette[status]??palette.other}}/>{status} <b>{counts.get(status)??0}</b></span>)}<small>Canonical elements in scope · independent of zoom</small></div>;
}
