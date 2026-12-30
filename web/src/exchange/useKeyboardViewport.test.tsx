import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useKeyboardViewport } from "./useKeyboardViewport";

function Sheet() {
  useKeyboardViewport();
  return <><textarea /><input type="checkbox" /></>;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("fits a sheet above the visual keyboard without hijacking zoom, toggles or text entry", async () => {
  const viewport = Object.assign(new EventTarget(), { height: 780, offsetTop: 0, scale: 1 });
  vi.stubGlobal("innerHeight", 780);
  vi.stubGlobal("visualViewport", viewport);
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const page = render(<Sheet />);
  const root = document.documentElement;
  const edit = screen.getByRole("textbox");
  const scroll = vi.fn();
  Object.assign(edit, { scrollIntoView: scroll });
  vi.spyOn(edit, "getBoundingClientRect").mockReturnValue(new DOMRect(8, 500, 290, 48));
  edit.focus();
  fireEvent.change(edit, { target: { value: "draft" } });
  await waitFor(() => expect(root).toHaveAttribute("data-editing"));
  expect(scroll).not.toHaveBeenCalled();
  Object.assign(viewport, { height: 420, offsetTop: 20 });
  viewport.dispatchEvent(new Event("resize"));
  await waitFor(() => expect(root.style.getPropertyValue("--keyboard-inset")).toBe("340px"));
  expect(root.style.getPropertyValue("--viewport-top")).toBe("20px");
  expect(root.style.getPropertyValue("--visible-height")).toBe("420px");
  expect(scroll).toHaveBeenCalledOnce();
  viewport.scale = 2;
  viewport.dispatchEvent(new Event("resize"));
  await waitFor(() => expect(root.style.getPropertyValue("--visible-height")).toBe(""));
  expect(scroll).toHaveBeenCalledOnce();
  expect(edit).toHaveValue("draft");
  screen.getByRole("checkbox").focus();
  await waitFor(() => expect(root).not.toHaveAttribute("data-editing"));
  edit.focus();
  await waitFor(() => expect(root).toHaveAttribute("data-editing"));
  page.unmount();
  expect(root).not.toHaveAttribute("data-editing");
});

it.each(["pointerup", "pointercancel"])("keeps the dock away until %s when an input blurs mid-tap", async finish => {
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  render(<Sheet />);
  const root = document.documentElement;
  screen.getByRole("textbox").focus();
  await waitFor(() => expect(root).toHaveAttribute("data-editing"));
  const target = screen.getByRole("checkbox");
  fireEvent.pointerDown(target);
  target.focus();
  await new Promise(resolve => requestAnimationFrame(resolve));
  expect(root).toHaveAttribute("data-editing");
  fireEvent(target, new Event(finish, { bubbles: true }));
  await waitFor(() => expect(root).not.toHaveAttribute("data-editing"));
});
