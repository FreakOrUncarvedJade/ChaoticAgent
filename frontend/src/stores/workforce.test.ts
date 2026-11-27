import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useWorkforceStore } from "./workforce";

describe("workforce store", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("marks admins as managers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              role: "admin",
              teams: [{ id: "t1", name: "A店" }],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );
    const store = useWorkforceStore();
    await store.load();
    expect(store.role).toBe("admin");
    expect(store.teams[0].name).toBe("A店");
  });

  it("marks employees when no manager teams", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ role: "employee", teams: [] }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );
    const store = useWorkforceStore();
    await store.load();
    expect(store.role).toBe("employee");
  });
});
