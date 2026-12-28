// Pure, DOM-free logic for the visual memory graph: the deterministic
// force-directed layout, node sizing, search matching and neighbourhood
// lookups live here so they are unit-testable without a browser and the
// component stays focused on wiring + rendering. No graph library — the
// layout is ~80 lines of repulsion + springs, seeded from the node ids so
// the same memories always land in the same map.

import type { MemoryGraphEdge, MemoryGraphNode } from "@/lib/api";

export interface PositionedNode extends MemoryGraphNode {
  x: number;
  y: number;
  /** Circle radius in viewBox units: reinforced/connected memories read bigger. */
  radius: number;
  /** How many edges touch this node. */
  degree: number;
}

export interface GraphLayoutOptions {
  width?: number;
  height?: number;
  iterations?: number;
}

/** Degree (edge count) per node id; edges pointing at unknown ids are ignored. */
export function nodeDegrees(nodes: MemoryGraphNode[], edges: MemoryGraphEdge[]): Map<string, number> {
  const known = new Set(nodes.map((node) => node.id));
  const degrees = new Map<string, number>(nodes.map((node) => [node.id, 0]));
  for (const edge of edges) {
    if (!known.has(edge.source) || !known.has(edge.target) || edge.source === edge.target) continue;
    degrees.set(edge.source, (degrees.get(edge.source) ?? 0) + 1);
    degrees.set(edge.target, (degrees.get(edge.target) ?? 0) + 1);
  }
  return degrees;
}

/** Node radius: base size, growing slowly with mentions and connections. */
export function nodeRadius(mentions: number, degree: number): number {
  const reinforcement = Math.min(Math.log2(Math.max(mentions, 1)), 3); // caps at 8 mentions
  return 1.6 + 0.45 * reinforcement + 0.22 * Math.min(degree, 6);
}

// Stable 32-bit hash of the id — the layout seed, so reopening the graph
// shows the same map instead of a fresh shuffle every time.
function hashId(id: string): number {
  let hash = 2166136261;
  for (let index = 0; index < id.length; index += 1) {
    hash ^= id.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0) / 4294967296; // 0..1
}

/**
 * Lay the graph out in a `width`×`height` box (viewBox units).
 *
 * Deterministic force simulation: nodes start on a golden-angle spiral
 * (seeded jitter from the id hash), then repulsion between every pair,
 * springs along edges (stronger similarity = shorter rest length) and a
 * gentle pull to the centre settle the map. Positions are clamped inside
 * the box with a margin for the node radius. 120 nodes × 140 iterations
 * is ~1M pair steps — a few milliseconds, no worker needed.
 */
export function layoutMemoryGraph(
  nodes: MemoryGraphNode[],
  edges: MemoryGraphEdge[],
  options: GraphLayoutOptions = {},
): PositionedNode[] {
  const width = options.width ?? 100;
  const height = options.height ?? 72;
  const iterations = options.iterations ?? 140;
  if (nodes.length === 0) return [];

  const degrees = nodeDegrees(nodes, edges);
  const centreX = width / 2;
  const centreY = height / 2;

  interface Body {
    node: MemoryGraphNode;
    x: number;
    y: number;
    vx: number;
    vy: number;
    radius: number;
    degree: number;
  }
  const bodies: Body[] = nodes.map((node, index) => {
    const degree = degrees.get(node.id) ?? 0;
    if (nodes.length === 1) {
      return {
        node,
        x: centreX,
        y: centreY,
        vx: 0,
        vy: 0,
        radius: nodeRadius(node.mentions, degree),
        degree,
      };
    }
    // Golden-angle spiral: even coverage, no two nodes start stacked.
    const angle = index * 2.399963 + hashId(node.id) * 0.6;
    const spread = Math.sqrt((index + 0.5) / nodes.length);
    return {
      node,
      x: centreX + Math.cos(angle) * spread * (width / 2 - 6),
      y: centreY + Math.sin(angle) * spread * (height / 2 - 6),
      vx: 0,
      vy: 0,
      radius: nodeRadius(node.mentions, degree),
      degree,
    };
  });
  const byId = new Map(bodies.map((body) => [body.node.id, body]));
  const springs = edges.flatMap((edge) => {
    const source = byId.get(edge.source);
    const target = byId.get(edge.target);
    if (!source || !target || source === target) return [];
    // Similar memories rest closer: 26 units at the threshold, ~10 at 1.0.
    const rest = 26 - 16 * Math.min(Math.max(edge.similarity, 0), 1);
    return [{ source, target, rest }];
  });

  for (let step = 0; step < iterations; step += 1) {
    const cooling = 1 - step / (iterations + 1); // settle, don't oscillate
    // Repulsion between every pair (inverse-square, softened up close).
    for (let i = 0; i < bodies.length; i += 1) {
      for (let j = i + 1; j < bodies.length; j += 1) {
        const a = bodies[i];
        const b = bodies[j];
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let distanceSq = dx * dx + dy * dy;
        if (distanceSq < 0.01) {
          // Stacked nodes: nudge apart deterministically by index.
          dx = (i - j) * 0.1;
          dy = 0.1;
          distanceSq = dx * dx + dy * dy;
        }
        const force = Math.min(90 / distanceSq, 2.5) * cooling;
        const distance = Math.sqrt(distanceSq);
        const fx = (dx / distance) * force;
        const fy = (dy / distance) * force;
        a.vx += fx;
        a.vy += fy;
        b.vx -= fx;
        b.vy -= fy;
      }
    }
    // Springs along related-subject edges.
    for (const { source, target, rest } of springs) {
      const dx = target.x - source.x;
      const dy = target.y - source.y;
      const distance = Math.max(Math.hypot(dx, dy), 0.01);
      const force = ((distance - rest) / distance) * 0.045 * cooling;
      source.vx += dx * force;
      source.vy += dy * force;
      target.vx -= dx * force;
      target.vy -= dy * force;
    }
    // Integrate with damping + centre gravity, then clamp inside the box.
    for (const body of bodies) {
      body.vx += (centreX - body.x) * 0.006 * cooling;
      body.vy += (centreY - body.y) * 0.006 * cooling;
      body.x += body.vx;
      body.y += body.vy;
      body.vx *= 0.72;
      body.vy *= 0.72;
      const margin = body.radius + 1;
      body.x = Math.min(Math.max(body.x, margin), width - margin);
      body.y = Math.min(Math.max(body.y, margin), height - margin);
    }
  }

  return bodies.map((body) => ({
    ...body.node,
    x: body.x,
    y: body.y,
    radius: body.radius,
    degree: body.degree,
  }));
}

// Case- and accent-insensitive, same rule as the memory list search.
const normalizeText = (text: string) =>
  text
    .toLowerCase()
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "");

/** Ids whose text matches the query; an empty query matches everything. */
export function matchingNodeIds(nodes: MemoryGraphNode[], query: string): Set<string> {
  const needle = normalizeText(query.trim());
  if (!needle) return new Set(nodes.map((node) => node.id));
  return new Set(nodes.filter((node) => normalizeText(node.text).includes(needle)).map((node) => node.id));
}

/** The ids directly linked to `id`, strongest similarity first. */
export function neighborIds(id: string, edges: MemoryGraphEdge[]): string[] {
  return edges
    .flatMap((edge) => {
      if (edge.source === id) return [{ other: edge.target, similarity: edge.similarity }];
      if (edge.target === id) return [{ other: edge.source, similarity: edge.similarity }];
      return [];
    })
    .sort((a, b) => b.similarity - a.similarity || a.other.localeCompare(b.other))
    .map((entry) => entry.other);
}

/** Short label under a node: first words of the summary, ellipsised. */
export function nodeLabel(text: string, limit = 22): string {
  const collapsed = text.replace(/\s+/g, " ").trim();
  if (collapsed.length <= limit) return collapsed;
  const cut = collapsed.slice(0, limit - 1).replace(/\s+\S*$/, "");
  return `${cut || collapsed.slice(0, limit - 1)}…`;
}
