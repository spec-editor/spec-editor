// Module workers require a same-origin constructor URL. Import the actual
// cross-port asset through a blob bootstrap, then release it on termination.
export function moduleWorker(url:URL){
  if(url.origin===location.origin)return new Worker(url,{type:'module'});
  const bootstrap=URL.createObjectURL(new Blob([`import ${JSON.stringify(url.href)};`],{type:'text/javascript'}));
  let worker:Worker;try{worker=new Worker(bootstrap,{type:'module'});}catch(error){URL.revokeObjectURL(bootstrap);throw error;}const terminate=worker.terminate.bind(worker);
  worker.terminate=()=>{URL.revokeObjectURL(bootstrap);terminate();};return worker;
}
