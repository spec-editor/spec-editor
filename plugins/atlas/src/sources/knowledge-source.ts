import {type SpeechInputPort} from '../voice/providers';
import type { BpmnDocument, ErDocument, ElementDetail, PreparedCatalog, PreparedValidation, Snapshot, UmlDocument } from '../contracts';

export interface KnowledgeSource {
  speech?:SpeechInputPort;
  discuss?:import('../embedding/host-api').DiscussPort;
  updateError?():string|null;
  subscribe?(listener:()=>void):()=>void;
  snapshot(signal?: AbortSignal): Promise<Snapshot>;
  element(id: string, signal?: AbortSignal): Promise<ElementDetail>;
  uml(signal?: AbortSignal): Promise<UmlDocument>;
  bpmn(signal?: AbortSignal): Promise<BpmnDocument>;
  er(signal?: AbortSignal): Promise<ErDocument>;
  prepared(signal?:AbortSignal):Promise<PreparedCatalog>;
  validatePrepared(value:unknown,signal?:AbortSignal):Promise<PreparedValidation>;
}

