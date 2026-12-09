/**
 * Node renderer registry: a profile's `nodeRenderer` key resolves to the node
 * component GraphCanvas draws its nodes with.
 *
 * @implements COM-1108
 */
import type { ComponentType } from "react";
import type { NodeProps } from "@xyflow/react";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type RegisteredNodeRenderer = ComponentType<NodeProps<any>>;

const renderers = new Map<string, RegisteredNodeRenderer>();

export function registerNodeRenderer(key: string, component: RegisteredNodeRenderer): void {
  renderers.set(key, component);
}

export function getNodeRenderer(key: string | undefined): RegisteredNodeRenderer | undefined {
  return key ? renderers.get(key) : undefined;
}
