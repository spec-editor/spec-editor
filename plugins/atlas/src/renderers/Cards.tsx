import { memo } from 'react';
import { Handle, Position, useStore, type NodeProps } from '@xyflow/react';
import type { CanvasNode } from '../projections/generic';

export const KnowledgeCard = memo(function KnowledgeCard({ data }: NodeProps<CanvasNode>) {
  const zoom = useStore(state => state.transform[2]);
  const compact = zoom < 0.55;
  return <div className={`knowledge-card ${data.aspect ? 'aspect-card' : 'element-card'} ${compact ? 'compact' : ''}`}
    style={{ '--aspect-color': data.color } as React.CSSProperties} data-testid={data.aspect ? `aspect-${data.aspect.id}` : `element-${data.element!.id}`}>
    <Handle type="target" position={Position.Left} />
    {data.aspect ? <>
      <div className="card-eyebrow"><span className="package-glyph" /> ASPECT {data.aspect.kernelAdded && <span className="kernel-badge">KERNEL</span>}</div>
      <h2>{data.label}</h2>
      <div className="aspect-count">{data.members.toLocaleString()} <span>elements</span></div>
      {!compact && <div className="type-list">{data.aspect.elementTypes.slice(0, 3).join(' · ')}{data.aspect.elementTypes.length > 3 && ' · …'}</div>}
      <button className="card-open nodrag nopan" aria-label={`Open ${data.label}`} onClick={event => { event.stopPropagation(); data.open(); }}>Explore aspect <span>↗</span></button>
    </> : <>
      <div className="card-eyebrow">{data.element!.elementType} <span className="status-dot" /> {data.element!.status}</div>
      <h3>{data.label || data.element!.id}</h3>
      <div className="card-footer"><code>{data.element!.id}</code>{!compact && <span>{data.relationshipCount} records</span>}
        {data.members > 0 && <button className="nodrag nopan" aria-label={`Open ${data.element!.id}`} onClick={event => { event.stopPropagation(); data.open(); }}>{data.members} children ↗</button>}</div>
    </>}
    <Handle type="source" position={Position.Right} />
  </div>;
});

