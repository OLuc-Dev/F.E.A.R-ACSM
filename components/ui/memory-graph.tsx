"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Loader2, RotateCcw, Search, Waypoints, X } from "lucide-react";

import { ApiError, getMemoryGraph, type MemoryGraphResponse } from "@/lib/api";
import {
  layoutMemoryGraph,
  matchingNodeIds,
  neighborIds,
  nodeLabel,
  type PositionedNode,
} from "@/lib/memory-graph";
import {
  MEMORY_COPY,
  graphTruncationNote,
  humanizeSource,
  mentionsLabel,
  timeAgo,
} from "@/lib/memory-helpers";

// viewBox geometry: the SVG scales to the panel width, height follows.
const WIDTH = 100;
const HEIGHT = 72;
// Labels under every node only stay readable on small maps; past this the
// selected node's detail card carries the text instead.
const LABEL_LIMIT = 24;

/**
 * The visual memory graph: each memory is a node, lines link related
 * subjects (embedding similarity, computed on the backend from the vectors
 * already stored). Own SVG + deterministic layout (lib/memory-graph) — no
 * graph library. Colours come from the theme variables, so the retro
 * terminal theme re-tones the map green with everything else.
 *
 * Owner-only on the backend; a 403 gets its own honest message instead of
 * the generic load error. Search dims non-matching nodes (the map keeps its
 * shape); clicking a node shows its text, date and neighbours.
 */
export function MemoryGraph() {
  const [graph, setGraph] = useState<MemoryGraphResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<"owner" | "error" | null>(null);
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      setGraph(await getMemoryGraph());
    } catch (error) {
      setLoadError(error instanceof ApiError && error.status === 403 ? "owner" : "error");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const positioned = useMemo(
    () => (graph ? layoutMemoryGraph(graph.nodes, graph.edges, { width: WIDTH, height: HEIGHT }) : []),
    [graph],
  );
  const byId = useMemo(() => new Map(positioned.map((node) => [node.id, node])), [positioned]);
  const matches = useMemo(
    () => (graph ? matchingNodeIds(graph.nodes, query) : new Set<string>()),
    [graph, query],
  );
  const searching = query.trim().length > 0;
  const selected: PositionedNode | null =
    selectedId && byId.has(selectedId) ? (byId.get(selectedId) as PositionedNode) : null;
  const neighbors = useMemo(
    () => (graph && selected ? neighborIds(selected.id, graph.edges) : []),
    [graph, selected],
  );
  const neighborSet = useMemo(() => new Set(neighbors), [neighbors]);
  const showLabels = positioned.length <= LABEL_LIMIT;
  const truncation = graph ? graphTruncationNote(graph.nodes.length, graph.total) : null;

  if (loading) {
    return (
      <p className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-overlay/10 bg-overlay/[0.02] px-3 py-4 text-[13px] text-muted-foreground/70">
        <Loader2 className="size-3.5 animate-spin" />
        {MEMORY_COPY.loading}
      </p>
    );
  }

  if (loadError) {
    return (
      <div className="space-y-2.5 rounded-xl border border-danger/25 bg-danger/[0.06] px-3 py-4 text-center">
        <p className="flex items-center justify-center gap-2 text-[13px] text-danger">
          <AlertTriangle className="size-3.5 shrink-0" />
          {loadError === "owner" ? MEMORY_COPY.graphOwnerOnly : MEMORY_COPY.graphLoadError}
        </p>
        {loadError === "error" && (
          <button
            onClick={() => void load()}
            className="tap inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-overlay/10 bg-overlay/[0.04] px-3 text-[13px] text-foreground hover:bg-overlay/[0.08]"
          >
            <RotateCcw className="size-3.5" />
            {MEMORY_COPY.retry}
          </button>
        )}
      </div>
    );
  }

  if (!graph || graph.nodes.length === 0) {
    return (
      <div className="space-y-1 rounded-xl border border-dashed border-overlay/10 bg-overlay/[0.02] px-3 py-5 text-center">
        <Waypoints className="mx-auto size-4 text-brand/60" />
        <p className="text-[13px] text-foreground/80">{MEMORY_COPY.graphEmpty}</p>
        <p className="text-[12px] leading-5 text-muted-foreground/60">{MEMORY_COPY.graphEmptySupport}</p>
      </div>
    );
  }

  const nodeOpacity = (node: PositionedNode): number => {
    if (searching && !matches.has(node.id)) return 0.15;
    if (selected && node.id !== selected.id && !neighborSet.has(node.id)) return 0.35;
    return 1;
  };

  return (
    <div className="space-y-2.5">
      <p className="text-[12px] leading-5 text-muted-foreground/70">{MEMORY_COPY.graphHint}</p>

      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground/60" />
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          aria-label="Buscar no grafo de memórias"
          placeholder={MEMORY_COPY.graphSearchPlaceholder}
          className="h-9 w-full rounded-xl border border-overlay/10 bg-overlay/[0.03] pl-9 pr-9 text-sm outline-none transition placeholder:text-muted-foreground/50 focus:border-brand/40 focus:bg-overlay/[0.05]"
        />
        {query && (
          <button
            onClick={() => setQuery("")}
            aria-label="Limpar busca"
            className="tap absolute right-2 top-1/2 grid size-6 -translate-y-1/2 place-items-center rounded-md text-muted-foreground hover:bg-overlay/[0.06] hover:text-foreground"
          >
            <X className="size-3.5" />
          </button>
        )}
      </div>

      {searching && matches.size === 0 ? (
        <p className="rounded-xl border border-dashed border-overlay/10 bg-overlay/[0.02] px-3 py-5 text-center text-[13px] text-muted-foreground/70">
          {MEMORY_COPY.graphNoResults}
        </p>
      ) : (
        <div className="overflow-hidden rounded-xl border border-overlay/10 bg-overlay/[0.02]">
          <svg
            viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
            className="block h-auto w-full"
            role="group"
            aria-label={`Grafo com ${graph.nodes.length} memórias e ${graph.edges.length} ligações`}
          >
            {graph.edges.map((edge) => {
              const source = byId.get(edge.source);
              const target = byId.get(edge.target);
              if (!source || !target) return null;
              const touchesSelected =
                selected !== null && (edge.source === selected.id || edge.target === selected.id);
              const dimmed =
                (searching && !(matches.has(edge.source) && matches.has(edge.target))) ||
                (selected !== null && !touchesSelected);
              return (
                <line
                  key={`${edge.source}-${edge.target}`}
                  x1={source.x}
                  y1={source.y}
                  x2={target.x}
                  y2={target.y}
                  stroke="rgb(var(--brand-rgb))"
                  strokeWidth={touchesSelected ? 0.45 : 0.18 + edge.similarity * 0.25}
                  strokeOpacity={dimmed ? 0.05 : touchesSelected ? 0.85 : 0.12 + edge.similarity * 0.35}
                />
              );
            })}
            {positioned.map((node) => {
              const isSelected = selected?.id === node.id;
              return (
                <g
                  key={node.id}
                  role="button"
                  tabIndex={0}
                  aria-label={node.text}
                  aria-pressed={isSelected}
                  opacity={nodeOpacity(node)}
                  className="cursor-pointer outline-none"
                  onClick={() => setSelectedId(isSelected ? null : node.id)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      setSelectedId(isSelected ? null : node.id);
                    }
                  }}
                >
                  <title>{node.text}</title>
                  {/* Generous invisible hit area: the visible dot is small. */}
                  <circle cx={node.x} cy={node.y} r={Math.max(node.radius + 1.6, 3.2)} fill="transparent" />
                  {isSelected && (
                    <circle
                      cx={node.x}
                      cy={node.y}
                      r={node.radius + 1.1}
                      fill="none"
                      stroke="hsl(var(--energy))"
                      strokeWidth={0.35}
                      strokeOpacity={0.9}
                    />
                  )}
                  <circle
                    cx={node.x}
                    cy={node.y}
                    r={node.radius}
                    fill={isSelected ? "hsl(var(--energy))" : "rgb(var(--brand-rgb))"}
                    fillOpacity={isSelected ? 0.95 : 0.55 + Math.min(node.degree, 6) * 0.07}
                    stroke="rgb(var(--brand-rgb))"
                    strokeWidth={0.25}
                    strokeOpacity={0.8}
                  />
                  {(showLabels || isSelected) && (
                    <text
                      x={node.x}
                      y={node.y + node.radius + 2.6}
                      textAnchor="middle"
                      fontSize={2.4}
                      fill="hsl(var(--muted-foreground))"
                      className="pointer-events-none select-none"
                    >
                      {nodeLabel(node.text)}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
        </div>
      )}

      {selected ? (
        <div className="space-y-1.5 rounded-xl border border-brand/25 bg-brand/[0.05] px-3 py-2.5">
          <p className="text-sm leading-5 text-foreground/90">{selected.text}</p>
          <p className="label-tn text-muted-foreground/60">
            {humanizeSource(selected.source)} · {timeAgo(selected.timestamp)}
            {mentionsLabel(selected.mentions) ? ` · ${mentionsLabel(selected.mentions)}` : ""}
          </p>
          {neighbors.length > 0 ? (
            <div className="space-y-1 pt-0.5">
              <p className="label-tn text-muted-foreground/50">{MEMORY_COPY.graphRelated}</p>
              <div className="flex flex-wrap gap-1.5">
                {neighbors.map((id) => {
                  const neighbor = byId.get(id);
                  if (!neighbor) return null;
                  return (
                    <button
                      key={id}
                      onClick={() => setSelectedId(id)}
                      className="tap max-w-full truncate rounded-full border border-overlay/10 bg-overlay/[0.04] px-2.5 py-1 text-[11px] text-muted-foreground hover:text-foreground"
                    >
                      {nodeLabel(neighbor.text, 34)}
                    </button>
                  );
                })}
              </div>
            </div>
          ) : (
            <p className="text-[12px] leading-5 text-muted-foreground/60">{MEMORY_COPY.graphIsolated}</p>
          )}
        </div>
      ) : (
        <p className="text-[11px] leading-4 text-muted-foreground/50">{MEMORY_COPY.graphSelectHint}</p>
      )}

      {truncation && <p className="text-[11px] leading-4 text-muted-foreground/50">{truncation}</p>}
    </div>
  );
}
