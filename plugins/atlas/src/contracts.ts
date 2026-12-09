export type { Snapshot } from './generated/Snapshot';
export type { Aspect } from './generated/Aspect';
export type { ElementSummary } from './generated/ElementSummary';
export type { ElementDetail } from './generated/ElementDetail';
export type { Relationship } from './generated/Relationship';
export type { UmlDocument } from './generated/UmlDocument';
export type { BpmnDocument } from './generated/BpmnDocument';
export type { ErDocument } from './generated/ErDocument';
export type { ErEntity } from './generated/ErEntity';
export type { ErField } from './generated/ErField';
export type { ErRelationship } from './generated/ErRelationship';
export type { BpmnProcess } from './generated/BpmnProcess';
export type {BpmnSequenceFlow} from './generated/BpmnSequenceFlow';
export type { UmlElement } from './generated/UmlElement';
export type { UmlKind } from './generated/UmlKind';
export type { UmlMember } from './generated/UmlMember';
export type { UmlRelationshipKind } from './generated/UmlRelationshipKind';
export type { CodeLocation } from './generated/CodeLocation';
export type { PreparedView } from './generated/PreparedView';
export type { PreparedCatalog } from './generated/PreparedCatalog';
export type { PreparedValidation } from './generated/PreparedValidation';
export type { PreparedLens } from './generated/PreparedLens';
export type { PreparedAnnotation } from './generated/PreparedAnnotation';
export type { PreparedState } from './generated/PreparedState';
export type { PreparedEvidence } from './generated/PreparedEvidence';
export type { PreparedRequestContext } from './generated/PreparedRequestContext';
export type { SpeechStatus } from './generated/SpeechStatus';
export type { SpeechTranscript } from './generated/SpeechTranscript';
export type { VoicePreparedRequest } from './generated/VoicePreparedRequest';
export type { PreparedCoverage } from './generated/PreparedCoverage';
export type { CoverageAssessment } from './generated/CoverageAssessment';
export type { CoverageMapping } from './generated/CoverageMapping';
export type { EvidenceState } from './generated/EvidenceState';
export type { PreparedTraces } from './generated/PreparedTraces';
export type { PreparedTracePath } from './generated/PreparedTracePath';
export type { PreparedWork } from './generated/PreparedWork';
export type { PreparedWorkItem } from './generated/PreparedWorkItem';

export interface Point { x: number; y: number }
export interface Camera extends Point { zoom: number }
export interface Location { aspect: string | null; parent: string | null }
export type Selection = { kind: 'element' | 'aspect' | 'group'; id: string } | { kind: 'links'; ids: string[]; anchorId?:string } | {kind:'coveragePair';sourceId:string;targetId:string;mappingIds:string[]} | {kind:'trace';pathId:string;hop:number|null} | {kind:'workItem';id:string} | null;
export type GraphScope = {kind:'project'} | {kind:'prepared';viewId:string};
export type Representation='map'|'coverage'|'traces'|'work'|'priority'|'gaps';
export interface Frame { location: Location; selection: Selection; camera: Camera | null; limit: number; scope:GraphScope; lensId:string|null; preparedView:import('./generated/PreparedView').PreparedView|null; representation:Representation; dataNotation?:'crowFoot'|'uml' }
export type Destination=Pick<Frame,'location'|'selection'|'camera'|'limit'>;

export interface LayoutRequest {
  jobId: number;
  strategy?: 'overview' | 'layered';
  direction?: 'LR' | 'TB';
  rankSep?:number;
  nodeSep?:number;
  viewport?: { width: number; height: number };
  nodes: { id: string; width: number; height: number }[];
  edges: { id: string; source: string; target: string }[];
}
export interface LayoutResult { jobId: number; positions: Record<string, Point>; durationMs: number }


export type {HostSnapshot} from './generated/HostSnapshot';
export type {EmbeddingElement} from './generated/EmbeddingElement';
export type {NotationProfile} from './generated/NotationProfile';

export type {HostPatch} from './generated/HostPatch';
export type {WriteAcknowledgement} from './generated/WriteAcknowledgement';
