<script setup lang="ts">
import { computed } from 'vue'
import type { Citation } from './api'
import { renderAnswer } from './markdown'
import 'katex/dist/katex.min.css'

const props = defineProps<{ text: string; citations: Citation[] }>()
const emit = defineEmits<{ evidence: [event: MouseEvent, citationId: string] }>()
const content = computed(() => renderAnswer(props.text, props.citations))

function openCitation(event: MouseEvent) {
  const target = event.target instanceof Element ? event.target.closest<HTMLButtonElement>('button[data-evidence-id]') : null
  if (target?.dataset.evidenceId) emit('evidence', event, target.dataset.evidenceId)
}
</script>

<template>
  <div class="answer-text" @click="openCitation" v-html="content"></div>
</template>
