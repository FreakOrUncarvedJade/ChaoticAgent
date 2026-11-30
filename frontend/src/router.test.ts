// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

vi.mock("./api/workforce", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api/workforce")>();
  return { ...actual, fetchProfile: vi.fn() };
});

import { fetchProfile } from "./api/workforce";
import { router } from "./router";
import { useAuthStore } from "./stores/auth";

let userSeq = 0;

function signIn(role: "admin" | "manager" | "employee", isAdmin = false): void {
  vi.mocked(fetchProfile).mockResolvedValue({
    role,
    teams: [],
    employee_id: role === "employee" ? "e1" : null,
  });
  setActivePinia(createPinia());
  userSeq += 1;
  const auth = useAuthStore();
  auth.loaded = true;
  auth.user = { id: `u${userSeq}`, username: `user${userSeq}`, is_admin: isAdmin } as never;
}

describe("router guard", () => {
  it("redirects employees away from the assistant page", async () => {
    signIn("employee");
    await router.push("/workforce/assistant");
    expect(router.currentRoute.value.name).toBe("me");
  });

  it("redirects employees away from admin-only pages", async () => {
    signIn("employee");
    for (const path of ["/templates", "/settings/api", "/settings/kb", "/audit", "/"]) {
      await router.push(path);
      expect(router.currentRoute.value.name).toBe("me");
    }
  });

  it("redirects managers away from admin-only pages", async () => {
    signIn("manager");
    for (const path of ["/templates", "/settings/api", "/settings/kb", "/audit", "/"]) {
      await router.push(path);
      expect(router.currentRoute.value.name).toBe("workforce");
    }
    await router.push("/workforce/todos");
    expect(router.currentRoute.value.name).toBe("workforce-todos");
  });

  it("redirects managers away from the employee portal", async () => {
    signIn("manager");
    await router.push("/me");
    expect(router.currentRoute.value.name).toBe("workforce");
  });
});