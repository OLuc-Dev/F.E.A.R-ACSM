import { describe, expect, it } from "vitest";

import type { MemoryGraphEdge, MemoryGraphNode } from "@/lib/api";
import {
  layoutMemoryGraph,
  matchingNodeIds,
  neighborIds,
  nodeDegrees,
  nodeLabel,
  nodeRadius,
} from "@/lib/memory-graph";

const node = (id: string, text = `memória ${id}`, mentions = 1): MemoryGraphNode => ({
  id,
  text,
  source: "conversation",
  timestamp: 1_800_000_000,
  first_seen: 1_800_000_000,
  mentions,
});

const edge = (source: string, target: string, similarity = 0.8): MemoryGraphEdge => ({
  source,
  target,
  similarity,
});

describe("layoutMemoryGraph", () => {
  it("returns nothing for an empty graph", () => {
    expect(layoutMemoryGraph([], [])).toEqual([]);
  });

  it("centres a single node", () => {
    const [only] = layoutMemoryGraph([node("a")], [], { width: 100, height: 72 });
    expect(only.x).toBe(50);
    expect(only.y).toBe(36);
    expect(only.degree).toBe(0);
  });

  it("is deterministic: the same memories land in the same map", () => {
    const nodes = Array.from({ length: 30 }, (_, index) => node(`m-${index}`));
    const edges = [edge("m-0", "m-1"), edge("m-1", "m-2"), edge("m-5", "m-9")];
    const first = layoutMemoryGraph(nodes, edges);
    const second = layoutMemoryGraph(nodes, edges);
    expect(second.map((item) => [item.x, item.y])).toEqual(first.map((item) => [item.x, item.y]));
  });

  it("keeps every node inside the box, even at the 120-node cap", () => {
    const nodes = Array.from({ length: 120 }, (_, index) => node(`m-${index}`, undefined, index % 9));
    const edges = Array.from({ length: 119 }, (_, index) => edge(`m-${index}`, `m-${index + 1}`));
    const laid = layoutMemoryGraph(nodes, edges, { width: 100, height: 72 });
    expect(laid).toHaveLength(120);
    for (const item of laid) {
      expect(item.x).toBeGreaterThanOrEqual(item.radius);
      expect(item.x).toBeLessThanOrEqual(100 - item.radius);
      expect(item.y).toBeGreaterThanOrEqual(item.radius);
      expect(item.y).toBeLessThanOrEqual(72 - item.radius);
      expect(Number.isFinite(item.x)).toBe(true);
      expect(Number.isFinite(item.y)).toBe(true);
    }
  });

  it("pulls linked nodes closer than unlinked ones", () => {
    const nodes = [node("a"), node("b"), node("longe")];
    const laid = layoutMemoryGraph(nodes, [edge("a", "b", 0.95)]);
    const byId = new Map(laid.map((item) => [item.id, item]));
    const distance = (left: string, right: string) => {
      const a = byId.get(left) as (typeof laid)[number];
      const b = byId.get(right) as (typeof laid)[number];
      return Math.hypot(a.x - b.x, a.y - b.y);
    };
    expect(distance("a", "b")).toBeLessThan(distance("a", "longe"));
  });

  it("ignores edges pointing at unknown nodes", () => {
    const laid = layoutMemoryGraph([node("a"), node("b")], [edge("a", "fantasma"), edge("a", "a")]);
    expect(laid.every((item) => item.degree === 0)).toBe(true);
  });
});

describe("nodeDegrees / nodeRadius", () => {
  it("counts edges per node", () => {
    const degrees = nodeDegrees([node("a"), node("b"), node("c")], [edge("a", "b"), edge("a", "c")]);
    expect(degrees.get("a")).toBe(2);
    expect(degrees.get("b")).toBe(1);
    expect(degrees.get("c")).toBe(1);
  });

  it("grows with mentions and degree, with caps", () => {
    expect(nodeRadius(1, 0)).toBeLessThan(nodeRadius(8, 0));
    expect(nodeRadius(8, 0)).toBe(nodeRadius(1000, 0)); // reinforcement caps
    expect(nodeRadius(1, 0)).toBeLessThan(nodeRadius(1, 6));
    expect(nodeRadius(1, 6)).toBe(nodeRadius(1, 60)); // degree caps
  });
});

describe("matchingNodeIds", () => {
  const nodes = [node("a", "Prefiro café forte"), node("b", "O Celta é verde")];

  it("matches everything on an empty query", () => {
    expect(matchingNodeIds(nodes, "  ")).toEqual(new Set(["a", "b"]));
  });

  it("is accent- and case-insensitive", () => {
    expect(matchingNodeIds(nodes, "CAFE")).toEqual(new Set(["a"]));
    expect(matchingNodeIds(nodes, "celta")).toEqual(new Set(["b"]));
    expect(matchingNodeIds(nodes, "zzz")).toEqual(new Set());
  });
});

describe("neighborIds", () => {
  it("returns neighbours strongest first, from either endpoint", () => {
    const edges = [edge("a", "b", 0.5), edge("c", "a", 0.9), edge("b", "c", 0.99)];
    expect(neighborIds("a", edges)).toEqual(["c", "b"]);
    expect(neighborIds("c", edges)).toEqual(["b", "a"]);
    expect(neighborIds("sozinho", edges)).toEqual([]);
  });
});

describe("nodeLabel", () => {
  it("keeps short text and ellipsises long text at a word boundary", () => {
    expect(nodeLabel("café forte")).toBe("café forte");
    const label = nodeLabel("prefiro café bem forte de manhã cedo");
    expect(label.length).toBeLessThanOrEqual(22);
    expect(label.endsWith("…")).toBe(true);
  });
});
