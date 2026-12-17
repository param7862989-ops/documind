import { afterEach, expect, it, vi } from "vitest";

import { sendChatMessage } from "@/lib/api";

afterEach(() => {
  vi.unstubAllGlobals();
});

it("shows validation errors as readable text", async () => {
  const body = { detail: [{ loc: ["body", "content"], msg: "String is too long" }, { msg: "Field required" }] };
  vi.stubGlobal("localStorage", { getItem: () => null });
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status: 422 })));
  await expect(sendChatMessage("x")).rejects.toThrow("String is too long. Field required");
});
