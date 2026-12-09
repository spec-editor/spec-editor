import { layoutPositions } from '../layout/dagre';
import type { LayoutRequest } from '../contracts';

self.onmessage = ({ data }: MessageEvent<LayoutRequest>) => {
  self.postMessage(layoutPositions(data));
};

