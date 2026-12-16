import type {ElementDetail,HostSnapshot,WriteAcknowledgement,PreparedCatalog,Point,SpeechStatus,SpeechTranscript,Representation} from '../contracts';
export type {Representation} from '../contracts';
export interface AtlasViewState {viewId:string|null;representation:Representation;}
export interface AtlasInitialView {viewId?:string;representation?:Representation;}
export interface WriteElementRequest {expectedRevision:string;intent:'create'|'update';id:string;aspect:string;elementType:string;title:string;status:string;parent:string|null;children?:string[];tags:string[];attributes:Record<string,unknown>;content?:string;}
export interface RelationshipRequest {expectedRevision:string;source:string;target:string;relationshipType:string;role:string;metadata:Record<string,unknown>;}
export interface Pins {profile:string;scope:string;positions:Record<string,Point>;}
export interface EditingPort {
  allocateId(request:{aspect:string;elementType:string}):Promise<string>;
  writeElement(request:WriteElementRequest):Promise<WriteAcknowledgement>;
  deleteElement(request:{id:string;expectedRevision:string}):Promise<WriteAcknowledgement>;
  addRelationship(request:RelationshipRequest):Promise<WriteAcknowledgement>;
  removeRelationship(request:{recordId:string;expectedRevision:string}):Promise<WriteAcknowledgement>;
  loadPins(request:{profile:string;scope:string}):Promise<Pins>;
  savePins(request:Pins):Promise<void>;
}
/** The host owns the shared core chat UI. */
export interface DiscussPresentation {
  title?:string;status?:string;elementType?:string;pinned?:boolean;context?:unknown;
  onPin?:()=>void;onReference?:(id:string,select:boolean)=>void;onHighlight?:(id:string|null)=>void;
  voice?:{status(signal:AbortSignal):Promise<{ready:boolean}>;record(signal:AbortSignal,onLimit:()=>void):Promise<{finish():Promise<Blob>;cancel():void}>;transcribe(audio:Blob,signal:AbortSignal):Promise<string>};
}
export interface DiscussPort {
  render(elementId:string|null,presentation?:DiscussPresentation):import('react').ReactNode;
  ask(request:{elementId:string|null;message:string;context?:unknown},signal?:AbortSignal):Promise<void>;
  stop(elementId:string|null):Promise<void>;
  subscribe?(elementId:string|null,listener:(state:{turns:number;busy:boolean;ready:boolean;completed:string|null})=>void):()=>void;
}
export type SpeechSettings={provider:'none'|'browser-whisper'|'host-whisper'|'cloud';language?:string;modelUrl?:string;modelSha256?:string;runtimeModuleUrl?:string;};
export interface HostSpeechPort {settings:SpeechSettings;status(signal?:AbortSignal):Promise<SpeechStatus>;transcribe(audio:Blob,language:string,signal:AbortSignal):Promise<SpeechTranscript>;}
export interface AtlasDiagnostics {
  revision:string; captureMs:number; captureWorkers:number; layoutMs:number|null;
  elements:number; relationships:number; visibleElements:number; eligibleElements:number;
  visibleLinkBundles:number; linkBundles:number; unresolvedTargets:number; diagnostics:number;
  consistency:string; layoutError:string|null;
}
export interface AtlasChromeOptions {
  /** Controlled edit mode; changing it preserves the workspace and camera. */
  editingEnabled?:boolean;
  /** Omit for the existing self-contained application chrome. */
  chrome?:'atlas'|'host';
  /** Optional neutral project-overview title in host mode; omitted by default. */
  overviewTitle?:string;
  /** The view question, shown in host mode after the last breadcrumb, separated by a colon. */
  viewQuestion?:string;
  /** Plain empty-inspector hint in host mode. */
  emptyInspectorHint?:string;
  /** React portal target owned by the host; null suspends the toolbar. */
  toolbarContainer?:HTMLElement|null;
  /** Optional canonical host tree root, equivalent to selectedId=null. */
  rootId?:string;
  /** Mount-time launch request. Resolve viewId through the host's prepared catalog. */
  initialView?:AtlasInitialView;
  /** Controlled representation. Internal switches request a change through onViewChange. */
  representation?:Representation;
  /** Initial resolved state and internal switches; controlled switches are change requests. */
  onViewChange?:(state:AtlasViewState)=>void;
  onDiagnostics?:(stats:AtlasDiagnostics)=>void;
}
export interface DuplicationPlace {
  path:string;
  start_line?:number;
  end_line?:number;
  startLine?:number;
  endLine?:number;
  symbol?:string;
  element_id?:string;
}
export interface DuplicationGroup {
  id:string;
  kind:string;
  title?:string;
  rule?:string;
  conflict:boolean;
  conflict_status?:string;
  conflict_reason?:string;
  elements:string[];
  code_places?:DuplicationPlace[];
  places?:DuplicationPlace[];
}
export interface DuplicationMetricsSummary {
  module_id?:string;
  title?:string;
  copy_share:number;
  copied_lines?:number;
  total_lines?:number;
  multi_place_rule_count:number;
  conflict_count:number;
}
export interface DuplicationReport {
  project?:DuplicationMetricsSummary;
  modules?:DuplicationMetricsSummary[];
  groups:DuplicationGroup[];
  text_report?:string;
}
// @implements WID-166
export interface AtlasHostApi extends AtlasChromeOptions {
  loadCoverage?:import('./coverage').LoadCoverage;
  overlays?:readonly import('./overlays').DiagramOverlay[];
  reportMetrics?(metrics:import('../wasm/metrics').WasmMetrics):void;
  loadSnapshot(signal?:AbortSignal):Promise<HostSnapshot>;
  loadElement(id:string,signal?:AbortSignal):Promise<ElementDetail>;
  editing?:EditingPort;
  speech?:HostSpeechPort;
  discuss?:DiscussPort;
  /** Methodology Atlas views, keyed by PreparedView.id; loaded only when requested. */
  loadPrepared?(signal?:AbortSignal):Promise<PreparedCatalog>;
  /** Last verify result per requirement and code or test element (`'*'` = the whole requirement); Traces matrix cells stay empty without it. */
  loadVerifyResults?(signal?:AbortSignal):Promise<Record<string,Record<string,{result:string;at?:string}>>>;
  /** Duplication groups and metrics for Traces duplication mode (WID-166). */
  loadDuplicationReport?(signal?:AbortSignal):Promise<DuplicationReport>;
  subscribe?(listener:(update:HostSnapshot|WriteAcknowledgement)=>void):()=>void;
}
