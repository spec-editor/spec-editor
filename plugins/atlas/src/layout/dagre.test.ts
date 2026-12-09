import { expect, test } from 'vitest';
import { layoutPositions } from './dagre';

test('positions a cyclic neighborhood with parallel records and an isolated aspect', () => {
  // Reduced from the real Data neighborhood that made Dagre's multigraph
  // edge-routing stage throw "intersection inside of the rectangle".
  const ids = ['data_entities', 'modules', 'sources', 'metrics', 'non_functional', 'user_scenarios', 'implementation', 'user_interface'];
  const pairs = [
    ['data_entities', 'modules'], ['data_entities', 'sources'], ['sources', 'data_entities'],
    ['metrics', 'data_entities'], ['non_functional', 'data_entities'], ['data_entities', 'user_scenarios'],
    ['data_entities', 'implementation'], ['data_entities', 'user_interface'], ['implementation', 'data_entities'],
    ['modules', 'data_entities'], ['data_entities', 'modules'], ['data_entities', 'non_functional'],
  ];
  const input = { jobId: 7, nodes: ids.map(id => ({ id, width: 310, height: 205 })), edges: pairs.map(([source, target], i) => ({ id: String(i), source, target })) };
  const output = layoutPositions(input);
  expect(output.jobId).toBe(7);
  expect(Object.keys(output.positions)).toHaveLength(ids.length);
  for (const point of Object.values(output.positions)) { expect(Number.isFinite(point.x)).toBe(true); expect(Number.isFinite(point.y)).toBe(true); }
  expect(input.edges).toHaveLength(12);
});
