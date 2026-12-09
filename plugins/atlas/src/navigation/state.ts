import type { Frame, Camera, Destination, PreparedView, Selection,Representation } from '../contracts';

export interface Navigation { current: Frame; history: Frame[]; transition: number; target:Frame|null }
const overview:Frame={ location: { aspect: null, parent: null }, selection: null, camera: null, limit: 60,scope:{kind:'project'},lensId:null,preparedView:null,representation:'map' };
export const initialNavigation: Navigation = {
  current:overview,history:[],transition:0,target:overview,
};
export type Action =
  | { type:'dataNotation';value:'crowFoot'|'uml';previousCamera:Camera }
  | { type: 'select'; selection: Selection }
  | { type: 'camera'; camera: Camera }
  | { type: 'go'; frame: Destination; previousCamera: Camera }
  | { type: 'goProject'; frame:Destination; previousCamera:Camera }
  | { type: 'prepare'; view:PreparedView; frame:Destination; previousCamera:Camera;projectScope?:boolean;representation?:Representation;initial?:boolean }
  | { type: 'scope'; kind:'project'|'prepared'; previousCamera:Camera }
  | { type: 'lens'; lensId:string|null; previousCamera:Camera }
  | { type: 'representation'; representation:Representation; previousCamera:Camera }
  | { type: 'hostRepresentation'; representation:Representation }
  | { type: 'investigate'; representation:Representation; selection:Selection; previousCamera:Camera }
  | { type: 'closeView'; previousCamera:Camera }
  | { type: 'back' };

export function navigate(state: Navigation, action: Action): Navigation {
  const push=(current:Frame,camera:Camera,move=true):Navigation=>({current,history:[...state.history,{...state.current,camera}],transition:state.transition+(move?1:0),target:move?current:null});
  switch (action.type) {
    case 'dataNotation': return (state.current.dataNotation??'crowFoot')===action.value?state:push({...state.current,dataNotation:action.value,camera:action.previousCamera},action.previousCamera,false);
    case 'select': return { ...state, current: { ...state.current, selection: action.selection }, target:null };
    case 'camera': return { ...state, current: { ...state.current, camera: action.camera } };
    case 'go': { const {location,selection,camera,limit}=action.frame;return push({...state.current,location,selection,camera,limit,representation:'map'},action.previousCamera); }
    case 'goProject': return push({...state.current,...action.frame,scope:{kind:'project'},representation:'map'},action.previousCamera);
    case 'prepare': {const current:Frame={...action.frame,dataNotation:state.current.dataNotation,scope:action.projectScope?{kind:'project'}:{kind:'prepared',viewId:action.view.id},lensId:action.view.lenses[0]?.id??null,preparedView:action.view,representation:action.representation??(action.view.traces?'traces':action.view.coverage?'coverage':action.view.work?'work':'map')};return action.initial?{current,history:[],transition:state.transition+1,target:current}:push(current,action.previousCamera);}
    case 'scope': return state.current.scope.kind===action.kind||(!state.current.preparedView&&action.kind==='prepared')?state:push({...state.current,camera:action.previousCamera,scope:action.kind==='project'?{kind:'project'}:{kind:'prepared',viewId:state.current.preparedView!.id}},action.previousCamera,false);
    case 'lens': return state.current.lensId===action.lensId||(action.lensId!==null&&!state.current.preparedView?.lenses.some(l=>l.id===action.lensId))?state:push({...state.current,camera:action.previousCamera,lensId:action.lensId},action.previousCamera,false);
    case 'representation': return state.current.representation===action.representation||!supportsRepresentation(state.current.preparedView,action.representation)?state:push({...state.current,camera:action.previousCamera,representation:action.representation},action.previousCamera,false);
    case 'hostRepresentation': return withRepresentation(state,action.representation);
    case 'investigate': return !supportsRepresentation(state.current.preparedView,action.representation)?state:push({...state.current,camera:action.previousCamera,representation:action.representation,selection:action.selection},action.previousCamera,false);
    case 'closeView': return !state.current.preparedView?state:push({...state.current,camera:action.previousCamera,scope:{kind:'project'},lensId:null,preparedView:null,representation:'map',selection:state.current.selection?.kind==='coveragePair'||state.current.selection?.kind==='trace'||state.current.selection?.kind==='workItem'?null:state.current.selection},action.previousCamera,false);
    case 'back': return state.history.length ? { current: state.history.at(-1)!, history: state.history.slice(0, -1), transition: state.transition + 1,target:state.history.at(-1)! } : state;
  }
}

export function supportsRepresentation(view:PreparedView|null,representation:Representation){
  return representation==='map'||(representation==='coverage'?Boolean(view?.coverage):representation==='traces'?Boolean(view?.traces):['work','priority','gaps'].includes(representation)&&Boolean(view?.work));
}

export function withRepresentation(state:Navigation,representation:Representation):Navigation {
  if(state.current.representation===representation)return state;
  return {...state,current:{...state.current,representation},target:state.target?{...state.target,representation}:null};
}

