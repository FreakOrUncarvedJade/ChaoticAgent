<script setup lang="ts">
import type { AssistantCitation } from "../../api/workforce";
import { formatCitation } from "./assistantLogic";

defineProps<{ citations: AssistantCitation[]; valid: boolean }>();
</script>

<template>
  <section v-if="citations.length || !valid" class="citations">
    <p v-if="!valid" class="warn">部分引用未在检索结果中找到，已忽略。</p>
    <h4 v-if="citations.length">参考出处</h4>
    <ul v-if="citations.length">
      <li v-for="citation in citations" :key="citation.chunk_id">
        <strong>{{ formatCitation(citation) }}</strong>
        <span>{{ citation.content }}</span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.citations { border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.citations h4 { margin: 0 0 6px; font-size: 13px; }
.citations ul { margin: 0; padding-left: 18px; }
.citations li { margin-bottom: 6px; }
.citations span { display: block; color: var(--muted); }
.warn { margin: 0 0 6px; color: #b45309; }
</style>
