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
