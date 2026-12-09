// The build generates the implementation and matching declarations into .local.
declare module '*viz_core.js' {
  export default function init(value:{module_or_path:ArrayBuffer}):Promise<unknown>;
  export function compile_host(value:string):string;
  export function validate_prepared(snapshot:string,value:string):string;
  export function trace_query(snapshot:string,value:string):string;
  export function coverage_query(snapshot:string,value:string):string;
}
