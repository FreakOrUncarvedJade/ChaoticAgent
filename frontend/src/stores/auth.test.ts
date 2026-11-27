import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../api/client";
import { useAuthStore } from "./auth";

vi.mock("../api/client", () => ({
  login: vi.fn(),
  logout: vi.fn(),
  fetchMe: vi.fn(),
  changePassword: vi.fn(),
}));

function userInfo(overrides: Partial<api.UserInfo> = {}): api.UserInfo {
  return {
    id: "u1",
    username: "emp001",
    created_at: null,
    last_login_at: null,
    is_admin: false,
    must_change_password: true,
    ...overrides,
  };
}

describe("auth store changePassword", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(api.changePassword).mockReset();
    vi.mocked(api.fetchMe).mockReset();
  });

  it("refreshes the user after a successful password change", async () => {
    const store = useAuthStore();
    store.user = userInfo();
    vi.mocked(api.changePassword).mockResolvedValue(undefined);
    vi.mocked(api.fetchMe).mockResolvedValue(userInfo({ must_change_password: false }));

    await store.changePassword("temp-pass", "new-pass-1");

    expect(api.changePassword).toHaveBeenCalledWith({
      old_password: "temp-pass",
      new_password: "new-pass-1",
    });
    expect(api.fetchMe).toHaveBeenCalledTimes(1);
    expect(store.user?.must_change_password).toBe(false);
    expect(store.user?.username).toBe("emp001");
  });
});
