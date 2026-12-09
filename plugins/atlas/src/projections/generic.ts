import {hostColor} from '../embedding/palette';
import {renderScene} from '../atlas/scene';
import type { Node, Edge } from '@xyflow/react';
import { MarkerType } from '@xyflow/react';
import type { Snapshot, Frame, Aspect, ElementSummary } from '../contracts';
import type { GraphIndex } from '../graph';

export const palette = [hostColor('#087f8c'), hostColor('#5867b4'), hostColor('#a45b3a'), hostColor('#8660a0'), hostColor('#3e7e60'), hostColor('#9a752d'), hostColor('#4c7390'), hostColor('#8a6170'), hostColor('#577869')];
export type CardData = Record<string, unknown> & {
  label: string; color: string; aspect?: Aspect; element?: ElementSummary; members: number; relationshipCount: number;
  open: () => void;
};
export type CanvasNode = Node<CardData, 'aspect' | 'element'>;
export interface Scene { nodes: CanvasNode[]; edges: Edge[]; totalMembers: number; totalBundles: number }

export function projectGeneric(snapshot: Snapshot, index: GraphIndex, frame: Frame, open: (id: string, kind: 'aspect' | 'element') => void): Scene {
  const { aspect, parent } = frame.location;
  const color = (id: string) => palette[Math.max(0, snapshot.aspects.findIndex(a => a.id === id)) % palette.length];
  if (!aspect) {
    const nodes: CanvasNode[] = snapshot.aspects.map(a => ({
      id: a.id, type: 'aspect', position: { x: 0, y: 0 }, width: 310, height: 205,
      selected: frame.selection?.kind === 'aspect' && frame.selection.id === a.id,
      data: { label: a.title, color: color(a.id), aspect: a, members: a.elementCount, relationshipCount: 0, open: () => open(a.id, 'aspect') },
    }));
    const bundles = new Map<string, { source: string; target: string; kind: string; ids: string[] }>();
    for (const edge of snapshot.relationships) {
      const source = index.byId.get(edge.source)?.aspect; const target = index.byId.get(edge.target)?.aspect;
      if (!source || !target || source === target) continue;
      const key = JSON.stringify([source, target, edge.relationshipType]);
      const bundle = bundles.get(key) ?? { source, target, kind: edge.relationshipType, ids: [] };
      bundle.ids.push(edge.id); bundles.set(key, bundle);
    }
    const visible = [...bundles.entries()].sort((a, b) => b[1].ids.length - a[1].ids.length)
      .slice(0, 12);
    const edges: Edge[] = visible.map(([id, bundle]) => ({ id, source: bundle.source, target: bundle.target,
      label: `${bundle.kind} · ${bundle.ids.length}`, markerEnd: { type: MarkerType.ArrowClosed, color: hostColor('#9aaeb9') },
      style: { stroke: hostColor('#9aaeb9'), strokeWidth: 1.3 }, labelStyle: { fontSize: 10, fill: hostColor('#526978') }, labelBgStyle: { fill: hostColor('#f7fafc') },
      data: { relationshipIds: bundle.ids }, }));
    return { nodes, edges, totalMembers: snapshot.elements.length, totalBundles: bundles.size };
  }
  const members = (index.byAspect.get(aspect) ?? []).filter(id => parent ? index.parent.get(id) === parent : !index.parent.has(id) || index.byId.get(index.parent.get(id)!)?.aspect !== aspect);
  // Explicit reveal keeps a selected element visible even in a bounded region.
  const selectedId = frame.selection?.kind === 'element' ? frame.selection.id : null;
  const shown = members.slice(0, frame.limit);
  if (selectedId && members.includes(selectedId) && !shown.includes(selectedId)) shown.unshift(selectedId);
  const nodes: CanvasNode[] = shown.map(id => {
    const el = index.byId.get(id)!;
    return { id, type: 'element', position: { x: 0, y: 0 }, width: 268, height: 120, selected: id === selectedId,
      data: { label: el.title, color: color(aspect), element: el, members: index.children.get(id)?.size ?? 0,
        relationshipCount: (index.outgoing.get(id)?.length ?? 0) + (index.incoming.get(id)?.length ?? 0), open: () => open(id, 'element') }, };
  });
  const known = new Set(shown);
  const edges: Edge[] = snapshot.relationships.filter(e => known.has(e.source) && known.has(e.target)).map(e => ({
    id: e.id, source: e.source, target: e.target, label: e.relationshipType,
    markerEnd: { type: MarkerType.ArrowClosed, color: hostColor('#a3b3bd') }, style: { stroke: hostColor('#a3b3bd') },
    labelStyle: { fontSize: 10 }, labelBgStyle: { fill: hostColor('#f7fafc') }, data: { relationshipIds: [e.id] },
  }));
  return { nodes, edges, totalMembers: members.length, totalBundles: edges.length };
}


// Generic rendering shares the stable spatial atlas and its semantic visibility
// rules. It changes presentation, never the canonical graph or its record IDs.
export function projectGenericAtlas(snapshot:Snapshot,...args:Parameters<typeof renderScene>){
  const scene=renderScene(...args),byId=new Map(snapshot.elements.map(e=>[e.id,e]));
  return {nodes:scene.nodes.map(node=>({...node,data:{...node.data,generic:true,genericType:node.data.tile.sourceId?byId.get(node.data.tile.sourceId)?.elementType:undefined}})),edges:scene.edges.map(edge=>({...edge,data:{...edge.data!,generic:true}}))};
}
