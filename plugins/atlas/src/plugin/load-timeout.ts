/** @implements COM-1893 */
export const WORKER_LOAD_TIMEOUT_MS=30_000;
const elementId=/\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d+\b/;
/** Resolves with the load, or rejects with a message naming the element id the worker reported, or saying the worker gave no answer. */
export function withLoadTimeout<T>(load:Promise<T>,timeoutMs=WORKER_LOAD_TIMEOUT_MS):Promise<T>{
  return new Promise<T>((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('The viz-core worker gave no answer within '+timeoutMs+' ms')),timeoutMs);
    load.then(value=>{clearTimeout(timer);resolve(value);},error=>{
      clearTimeout(timer);
      const message=error instanceof Error?error.message:String(error),id=elementId.exec(message)?.[0];
      reject(new Error(id?'The viz-core worker stopped loading at '+id+': '+message:message));
    });
  });
}
