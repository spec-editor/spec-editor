import type {ComponentType} from 'react';
import type {AtlasHostApi,AtlasChromeOptions} from '../embedding/host-api';
import type {DiagramOverlay} from '../embedding/overlays';
export interface ViewComponentProps extends AtlasChromeOptions {selectedId:string|null;onSelect:(id:string|null)=>void;setViewMode:(id:string)=>void;window:string;setWindow?:(value:string)=>void;theme?:'light'|'dark';overlays?:readonly DiagramOverlay[];teamCamera?:{x:number;y:number;zoom:number}|null;teamFollowLocked?:boolean;teamInspectorOpen?:boolean|null;onCameraChange?:(camera:{x:number;y:number;zoom:number})=>void;onInspectorOpenChange?:(open:boolean)=>void;}
export interface AtlasView {id:string;label:string;tip:string;timeAxis:'design';mediaAxis:'image';ownInspector:boolean;component:ComponentType<ViewComponentProps>;}
/** The complete top-level window.__specEditor contract, set before import.
 * @implements REQ-010: expose only the current host globals contract.
 * @implements COM-610#AC-16: use the current host contract name throughout Atlas.
 */
export interface AtlasHostGlobals {
  React:typeof import('react');ReactDOM:typeof import('react-dom');jsxRuntime:typeof import('react/jsx-runtime');
  xyflow:typeof import('@xyflow/react');
  atlas?:AtlasHostApi;
  api:{registerView(view:AtlasView):void;};
}
