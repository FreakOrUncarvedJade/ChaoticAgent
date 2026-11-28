import type { AssistantCitation, AssistantMessage } from "../../api/workforce";

export function trimMessages(messages: AssistantMessage[], max = 20): AssistantMessage[] {
  return messages.slice(-max);
}

export function formatCitation(citation: AssistantCitation): string {
  return `${citation.heading}（${citation.source}）`;
}

export function uncitedHits(hits: AssistantCitation[], citedIds: string[]): AssistantCitation[] {
  const cited = new Set(citedIds);
  return hits.filter((hit) => !cited.has(hit.chunk_id));
}

export function localDateToday(now: Date = new Date()): string {
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}
