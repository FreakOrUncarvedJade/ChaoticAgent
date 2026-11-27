import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { onUnauthorized } from "../api/client";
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

  it("does not mark the profile loaded when the fetch fails and retries on the next load", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ role: "manager", teams: [], employee_id: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);
    const store = useWorkforceStore();

    await expect(store.load()).resolves.toBe(false);
    expect(store.loaded).toBe(false);
    expect(store.profile).toBeNull();

    await expect(store.load()).resolves.toBe(true);
    expect(store.loaded).toBe(true);
    expect(store.role).toBe("manager");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("notifies the global unauthorized handler on 401", async () => {
    const handler = vi.fn();
    onUnauthorized(handler);
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "not authenticated" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );
    const store = useWorkforceStore();

    await expect(store.load()).resolves.toBe(false);
    expect(handler).toHaveBeenCalledTimes(1);
  });
});
