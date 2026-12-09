/**
 * @implements CON-078
 * AxisMatrix connector geometry: one straight segment on the line between the
 * two tile centres (horizontal on the same row, diagonal otherwise), clipped to
 * the source and destination tile borders. It never jogs or bends, even when
 * the line crosses a third tile; tiles paint above the connector layer.
 */
export interface Box {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

const centre = (r: Box) => ({ x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2 });

/** Point where the ray from the box centre towards (tx, ty) leaves the box. */
function exit(r: Box, tx: number, ty: number) {
  const c = centre(r);
  const dx = tx - c.x;
  const dy = ty - c.y;
  const hw = (r.right - r.left) / 2;
  const hh = (r.bottom - r.top) / 2;
  const s = Math.min(dx === 0 ? Infinity : hw / Math.abs(dx), dy === 0 ? Infinity : hh / Math.abs(dy), 1);
  return { x: c.x + dx * s, y: c.y + dy * s };
}

/** Path `M x y L x y` from the border of cell `a` to the border of cell `b`. */
export function connectorPath(a: Box, b: Box): string {
  const p = exit(a, centre(b).x, centre(b).y);
  const q = exit(b, centre(a).x, centre(a).y);
  return `M${p.x} ${p.y} L${q.x} ${q.y}`;
}
