import {useCallback,useRef,useState} from 'react';
import type {AtlasChromeOptions,AtlasViewState} from './host-api';
import {initialNavigation,navigate,supportsRepresentation,withRepresentation,type Action} from '../navigation/state';

/** Keep history in the representation actually displayed, even when a host declines a request. */
export function useViewNavigation(options:AtlasChromeOptions){
  const [stored,setNavigation]=useState(initialNavigation);
  const controlled=options.representation;
  const navigation=controlled===undefined?stored:withRepresentation(stored,supportsRepresentation(stored.current.preparedView,controlled)?controlled:'map');
  const current=useRef(initialNavigation),host=useRef(options);
  current.current=navigation;host.current=options;
  const dispatch=useCallback((action:Action,notify=true)=>{
    const previous=current.current,requested=navigate(previous,action);
    if(requested===previous)return;
    const controlled=host.current.representation;
    const next=controlled===undefined?requested:withRepresentation(requested,supportsRepresentation(requested.current.preparedView,controlled)?controlled:'map');
    current.current=next;setNavigation(next);
    const before=viewState(previous.current),after=viewState(requested.current);
    // Controlled switches request the intended value. A prop update acknowledges it;
    // until then the canvas continues to display the host's value.
    if(notify&&(before.viewId!==after.viewId||before.representation!==after.representation))host.current.onViewChange?.(after);
  },[]);
  return {navigation,dispatch};
}

export function viewState(frame:typeof initialNavigation.current):AtlasViewState {
  return {viewId:frame.preparedView?.id??null,representation:frame.representation};
}
