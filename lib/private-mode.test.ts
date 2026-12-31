// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

// Only the network side is faked; the hook itself is real. (No mockReset in
// a hook — see lib/use-conversation.test.ts; each test sets its own reply.)
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, getPrivateMode: vi.fn(), setPrivateMode: vi.fn() };
});

import { getPrivateMode, setPrivateMode } from "@/lib/api";
import { PRIVATE_MODE_POLL_MS, usePrivateMode } from "@/lib/private-mode";

const get = vi.mocked(getPrivateMode);
const set = vi.mocked(setPrivateMode);

afterEach(cleanup);

describe("usePrivateMode", () => {
  it("polls often enough for a voice toggle to show on the chip", () => {
    expect(PRIVATE_MODE_POLL_MS).toBeLessThanOrEqual(5_000);
  });

  it("follows the server state, so a voice toggle shows up", async () => {
    get.mockResolvedValue({ enabled: true });
    const { result } = renderHook(() => usePrivateMode({ active: true, pollMs: 10 }));
    await waitFor(() => expect(result.current.enabled).toBe(true));
  });

  it("does not poll while the panel is inactive", async () => {
    get.mockResolvedValue({ enabled: true });
    const before = get.mock.calls.length;
    const { result } = renderHook(() => usePrivateMode({ active: false, pollMs: 10 }));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(get.mock.calls.length).toBe(before);
    expect(result.current.enabled).toBe(false);
  });

  it("flips optimistically and settles on the server reply", async () => {
    get.mockResolvedValue({ enabled: false });
    set.mockResolvedValue({ enabled: true });
    const { result } = renderHook(() => usePrivateMode({ active: true, pollMs: 60_000 }));
    await waitFor(() => expect(get).toHaveBeenCalled());
    act(() => result.current.setEnabled(true));
    expect(result.current.enabled).toBe(true);
    expect(set).toHaveBeenCalledWith(true);
    await waitFor(() => expect(result.current.enabled).toBe(true));
  });
});
