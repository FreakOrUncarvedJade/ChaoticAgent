// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

vi.mock("./api/workforce", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api/workforce")>();
  return {
    ...actual,
    fetchProfile: vi.fn(async () => ({ role: "employee", teams: [], employee_id: "e1" })),
  };
});

import { router } from "./router";
import { useAuthStore } from "./stores/auth";

describe("router guard", () => {
  it("redirects employees away from the assistant page", async () => {
    setActivePinia(createPinia());
    const auth = useAuthStore();
    auth.loaded = true;
    auth.user = { id: "u1", username: "E1", is_admin: false } as never;
    await router.push("/workforce/assistant");
    expect(router.currentRoute.value.name).toBe("me");
  });
});
