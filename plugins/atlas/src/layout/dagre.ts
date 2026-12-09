import dagre from '@dagrejs/dagre';
import type { LayoutRequest, LayoutResult } from '../contracts';

export function layoutPositions(data: LayoutRequest): LayoutResult {
  const start = performance.now();
  if (data.strategy === 'overview') {
    const width = Math.max(...data.nodes.map(node => node.width), 1);
    const height = Math.max(...data.nodes.map(node => node.height), 1);
    const aspect = data.viewport ? data.viewport.width / Math.max(1, data.viewport.height) : 1.5;
    const columns = Math.max(1, Math.round(Math.sqrt(data.nodes.length * aspect * (height + 55) / (width + 65))));
    const positions = Object.fromEntries(data.nodes.map((node, i) => [node.id, { x: (i % columns) * (width + 65), y: Math.floor(i / columns) * (height + 55) }]));
    return { jobId: data.jobId, positions, durationMs: performance.now() - start };
  }
  // Only positional constraints enter Dagre. Parallel semantic records stay
  // intact in the scene/inspector. Dagre 3.1.1 can fail to route parallel edges
  // in cyclic graphs; its edge routes are not consumed by this adapter.
  const graph = new dagre.graphlib.Graph();
  graph.setGraph({ rankdir: data.direction??'LR', ranksep: data.rankSep??(data.direction==='TB'?70:110), nodesep: data.nodeSep??(data.direction==='TB'?70:35), marginx: 35, marginy: 35 });
  graph.setDefaultEdgeLabel(() => ({}));
  for (const node of data.nodes) graph.setNode(node.id, { width: node.width, height: node.height });
  for (const edge of data.edges) if (edge.source !== edge.target) graph.setEdge(edge.source, edge.target, {});
  dagre.layout(graph);
  const positions = Object.fromEntries(data.nodes.map(node => {
    const point = graph.node(node.id);
    return [node.id, { x: point.x - node.width / 2, y: point.y - node.height / 2 }];
  }));
  return { jobId: data.jobId, positions, durationMs: performance.now() - start };
}
