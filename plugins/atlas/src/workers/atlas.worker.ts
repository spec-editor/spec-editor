import { buildAtlas, type AtlasRequest, type AtlasResult } from '../atlas/model';

self.onmessage = ({data}: MessageEvent<AtlasRequest>) => {
  const start = performance.now();
  self.postMessage({jobId:data.jobId,atlas:buildAtlas(data),durationMs:performance.now()-start} satisfies AtlasResult);
};
