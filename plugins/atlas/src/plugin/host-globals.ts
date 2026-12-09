import type {AtlasHostGlobals} from './shell';

const path='window.__specEditor';
const object=(value:unknown):value is Record<string,unknown>=>value!==null&&(typeof value==='object'||typeof value==='function');
function moduleAt(host:Record<string,unknown>,key:string,keys:readonly string[],instruction:string){
  const value=host[key];
  if(!object(value))throw new Error(`${path}.${key} is missing: ${instruction}`);
  const missing=keys.filter(name=>value[name]===undefined||value[name]===null);
  if(missing.length)throw new Error(`${path}.${key} is incomplete (missing ${missing.join(', ')}): ${instruction}`);
  return value;
}

/** No runtime imports: this must execute before any shim destructures a module. */
export function validateHostGlobals(value:unknown):AtlasHostGlobals {
  if(!object(value))throw new Error(`${path} is missing: provide { React, ReactDOM, jsxRuntime, xyflow, atlas?, api } before importing the diagram view`);
  moduleAt(value,'React',['Children','Component','Fragment','PureComponent','StrictMode','Suspense','cloneElement','createContext','createElement','createRef','forwardRef','isValidElement','lazy','memo','startTransition','useCallback','useContext','useDeferredValue','useEffect','useId','useImperativeHandle','useInsertionEffect','useLayoutEffect','useMemo','useReducer','useRef','useState','useSyncExternalStore','useTransition','version'],'provide the full React module');
  moduleAt(value,'ReactDOM',['createPortal','flushSync'],'provide the ReactDOM module');
  moduleAt(value,'jsxRuntime',['jsx','jsxs','Fragment'],'provide the react/jsx-runtime module');
  moduleAt(value,'xyflow',['ReactFlow','ReactFlowProvider','Background','MiniMap','Controls','useReactFlow','getViewportForBounds','Handle','Position','MarkerType','BaseEdge','EdgeLabelRenderer','useStore'],'provide the full @xyflow/react module at the top level');
  const api=moduleAt(value,'api',['registerView'],'provide api.registerView(view)');
  if(typeof api.registerView!=='function')throw new Error(`${path}.api.registerView must be a function`);
  return value as unknown as AtlasHostGlobals;
}

export function hostGlobals():AtlasHostGlobals {
  // The host owns the Window.__specEditor type; Atlas validates the value instead of redeclaring it.
  return validateHostGlobals(typeof window==='undefined'?undefined:(window as unknown as {__specEditor?:unknown}).__specEditor);
}
