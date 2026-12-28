// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

// Mock only the network (same pattern as memory-tab.test.tsx).
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, getMemoryGraph: vi.fn() };
});

import { ApiError, getMemoryGraph, type MemoryGraphResponse } from "@/lib/api";
import { MEMORY_COPY } from "@/lib/memory-helpers";
import { MemoryGraph } from "@/components/ui/memory-graph";

const getGraph = vi.mocked(getMemoryGraph);

const sample: MemoryGraphResponse = {
  nodes: [
    {
      id: "cafe",
      text: "Prefiro café forte",
      source: "conversation",
      timestamp: Date.now() / 1000,
      first_seen: Date.now() / 1000,
      mentions: 3,
    },
    {
      id: "manha",
      text: "Acordo cedo para treinar",
      source: "voice",
      timestamp: Date.now() / 1000,
      first_seen: Date.now() / 1000,
      mentions: 1,
    },
    {
      id: "carro",
      text: "O Celta é verde",
      source: "conversation",
      timestamp: Date.now() / 1000,
      first_seen: Date.now() / 1000,
      mentions: 1,
    },
  ],
  edges: [{ source: "cafe", target: "manha", similarity: 0.82 }],
  total: 3,
  limit: 120,
};

afterEach(cleanup);

describe("MemoryGraph", () => {
  it("shows the loading state while the graph loads", () => {
    getGraph.mockImplementation(() => new Promise(() => {}));
    render(<MemoryGraph />);
    expect(screen.getByText(MEMORY_COPY.loading)).toBeTruthy();
  });

  it("shows a friendly empty state when there are no memories", async () => {
    getGraph.mockResolvedValue({ nodes: [], edges: [], total: 0, limit: 120 });
    render(<MemoryGraph />);
    expect(await screen.findByText(MEMORY_COPY.graphEmpty)).toBeTruthy();
    expect(screen.getByText(MEMORY_COPY.graphEmptySupport)).toBeTruthy();
  });

  it("renders one clickable node per memory", async () => {
    getGraph.mockResolvedValue(sample);
    render(<MemoryGraph />);
    expect(await screen.findByRole("button", { name: "Prefiro café forte" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Acordo cedo para treinar" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "O Celta é verde" })).toBeTruthy();
    expect(screen.getByText(MEMORY_COPY.graphSelectHint)).toBeTruthy();
  });

  it("clicking a node shows its text, date, mentions and neighbours", async () => {
    getGraph.mockResolvedValue(sample);
    render(<MemoryGraph />);
    fireEvent.click(await screen.findByRole("button", { name: "Prefiro café forte" }));
    expect(screen.getByText(/mencionada 3×/)).toBeTruthy();
    expect(screen.getByText(MEMORY_COPY.graphRelated)).toBeTruthy();
    // The neighbour chip jumps to the linked memory. (The SVG node shares the
    // accessible name; the chip is the HTML <button>.)
    const chip = screen
      .getAllByRole("button", { name: /Acordo cedo/ })
      .find((element) => element.tagName === "BUTTON");
    fireEvent.click(chip as HTMLElement);
    expect(screen.queryByText(/mencionada 3×/)).toBeNull();
  });

  it("says honestly when a node has no links", async () => {
    getGraph.mockResolvedValue(sample);
    render(<MemoryGraph />);
    fireEvent.click(await screen.findByRole("button", { name: "O Celta é verde" }));
    expect(screen.getByText(MEMORY_COPY.graphIsolated)).toBeTruthy();
  });

  it("search with no match shows the no-results state, not a blank map", async () => {
    getGraph.mockResolvedValue(sample);
    render(<MemoryGraph />);
    await screen.findByRole("button", { name: "Prefiro café forte" });
    fireEvent.change(screen.getByPlaceholderText(MEMORY_COPY.graphSearchPlaceholder), {
      target: { value: "zzzzz" },
    });
    expect(screen.getByText(MEMORY_COPY.graphNoResults)).toBeTruthy();
  });

  it("notes when the node cap hid older memories", async () => {
    getGraph.mockResolvedValue({ ...sample, total: 340 });
    render(<MemoryGraph />);
    expect(await screen.findByText(/de 340/)).toBeTruthy();
  });

  it("a 403 reads as owner-only, without a pointless retry", async () => {
    getGraph.mockRejectedValue(new ApiError("Só o dono", 403));
    render(<MemoryGraph />);
    expect(await screen.findByText(MEMORY_COPY.graphOwnerOnly)).toBeTruthy();
    expect(screen.queryByRole("button", { name: MEMORY_COPY.retry })).toBeNull();
  });

  it("a load failure is recoverable and never a fake empty graph", async () => {
    getGraph.mockRejectedValue(new Error("network down"));
    render(<MemoryGraph />);
    expect(await screen.findByText(MEMORY_COPY.graphLoadError)).toBeTruthy();
    expect(screen.getByRole("button", { name: MEMORY_COPY.retry })).toBeTruthy();
    expect(screen.queryByText(MEMORY_COPY.graphEmpty)).toBeNull();
  });
});
