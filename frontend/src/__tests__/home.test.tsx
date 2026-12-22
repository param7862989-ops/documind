import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Home from "@/app/page";
import { checkBackendHealth } from "@/lib/api";

vi.mock("@/lib/api", () => ({ checkBackendHealth: vi.fn(), getAuthToken: () => null }));

const health = { status: "healthy", service: "DocuMind API", version: "1.0.0", environment: "production" };

describe("Home backend status", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(checkBackendHealth).mockReset();
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("keeps checking while the backend wakes up", async () => {
    vi.mocked(checkBackendHealth).mockRejectedValueOnce(new Error("Failed to fetch")).mockResolvedValue(health);
    render(<Home />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText("Checking Backend...")).toBeTruthy();
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.getByText("Backend Online")).toBeTruthy();
  });

  it("reports offline when the backend never answers", async () => {
    vi.mocked(checkBackendHealth).mockRejectedValue(new Error("Failed to fetch"));
    render(<Home />);
    await act(() => vi.advanceTimersByTimeAsync(130_000));
    expect(screen.getByText("Backend Offline")).toBeTruthy();
  });
});
