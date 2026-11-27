import { beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useDraftHandoffStore } from "./draftHandoff";

describe("draft handoff store", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("hands the payload over once", () => {
    const store = useDraftHandoffStore();
    const payload = { template: "custom" } as never;
    store.set({ name: "AI生成-测试", payload });
    expect(store.take()?.name).toBe("AI生成-测试");
    expect(store.take()).toBeNull();
  });
});
