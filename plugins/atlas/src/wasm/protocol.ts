import type {HostSnapshot,Snapshot} from '../contracts';
import type {WasmMetrics} from './metrics';
export type CoreOperation={operation:'init';url:string}|{operation:'compile';packet:HostSnapshot}|{operation:'validatePrepared';snapshot:Snapshot;value:unknown}|{operation:'trace';snapshot:Snapshot;query:unknown}|{operation:'coverage';snapshot:Snapshot;view:unknown};
export type CoreRequest=CoreOperation&{id:number};
export interface CoreResponse {id:number;value?:unknown;metrics?:WasmMetrics;error?:string;}
