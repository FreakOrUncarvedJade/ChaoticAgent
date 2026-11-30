// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client";
import KbPage from "./KbPage.vue";

vi.mock("../api/client", () => ({
  listKbDocuments: vi.fn(),
  uploadKbDocument: vi.fn(),
  deleteKbDocument: vi.fn(),
  reindexKb: vi.fn(),
}));

const listing = {
  documents: [
    {
      name: "complaint.md",
      size_bytes: 2048,
      modified_at: "2026-11-30T08:00:00Z",
      chunks: 3,
      indexed: true,
    },
  ],
  corpus_version: "abc12345",
  semantic_available: true,
  rerank_available: false,
  chunks: 3,
};

const rebuilt = {
  name: "new.md",
  chunks: 4,
  corpus_version: "new12345",
  semantic_available: true,
  rerank_available: false,
};

function mountPage() {
  setActivePinia(createPinia());
  return mount(KbPage);
}

describe("KbPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(client.listKbDocuments).mockResolvedValue(listing);
  });

  it("renders status and document rows", async () => {
    const wrapper = mountPage();
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("abc12345");
    expect(text).toContain("complaint.md");
    expect(text).toContain("已索引");
    expect(text).toContain("2.0 KB");
  });

  it("uploads a selected markdown file and reloads the list", async () => {
    vi.mocked(client.uploadKbDocument).mockResolvedValue(rebuilt);
    const wrapper = mountPage();
    await flushPromises();

    const input = wrapper.find('input[type="file"]');
    Object.defineProperty(input.element, "files", {
      configurable: true,
      value: [{ name: "new.md", text: () => Promise.resolve("# 新制度\n\n## 一\n\n内容") }],
    });
    await input.trigger("change");
    await flushPromises();
    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(client.uploadKbDocument).toHaveBeenCalledWith({
      name: "new.md",
      content: "# 新制度\n\n## 一\n\n内容",
    });
    expect(client.listKbDocuments).toHaveBeenCalledTimes(2);
  });

  it("deletes a document after confirmation", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(client.deleteKbDocument).mockResolvedValue(rebuilt);
    const wrapper = mountPage();
    await flushPromises();

    await wrapper.find("tbody .btn-danger").trigger("click");
    await flushPromises();

    expect(client.deleteKbDocument).toHaveBeenCalledWith("complaint.md");
    expect(client.listKbDocuments).toHaveBeenCalledTimes(2);
  });

  it("shows the upstream error when the knowledge base is unavailable", async () => {
    vi.mocked(client.listKbDocuments).mockRejectedValue(new Error("知识库未配置"));
    const wrapper = mountPage();
    await flushPromises();
    expect(wrapper.text()).toContain("知识库未配置");
  });
});