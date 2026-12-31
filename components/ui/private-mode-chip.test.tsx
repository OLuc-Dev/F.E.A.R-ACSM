// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PrivateModeChip } from "@/components/ui/private-mode-chip";

afterEach(cleanup);

describe("PrivateModeChip", () => {
  it("on: unmistakable, and a click turns it off", () => {
    const onToggle = vi.fn();
    render(<PrivateModeChip enabled onToggle={onToggle} />);
    const chip = screen.getByRole("button", { name: /modo privado ligado, nada é gravado/i });
    expect(chip.textContent).toContain("Modo privado — nada é gravado");
    fireEvent.click(chip);
    expect(onToggle).toHaveBeenCalledWith(false);
  });

  it("off: a discreet button that turns it on", () => {
    const onToggle = vi.fn();
    render(<PrivateModeChip enabled={false} onToggle={onToggle} />);
    const chip = screen.getByRole("button", { name: /ligar o modo privado/i });
    fireEvent.click(chip);
    expect(onToggle).toHaveBeenCalledWith(true);
  });
});
