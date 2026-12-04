<script setup lang="ts">
import { ExternalLink } from 'lucide-vue-next'
import type { GraphRelation } from './knowledge'
import { relationLabels } from './knowledge'
defineProps<{ relation: GraphRelation }>()
const labels: Record<string, string> = { dataset: '数据集', split: '划分', value: '数值', metric: '指标', unit: '单位', conditions: '条件', version: '版本', scope: '范围', polarity: '方向' }
const values: Record<string, string> = { authors_claim: '论文陈述', experiment: '实验结果', cited_work: '引用工作', positive: '正向', negative: '否定' }
</script>
<template>
  <article class="graph-relation">
    <div class="graph-path"><strong>{{ relation.subject }}</strong><span>{{ relationLabels[relation.relation] ?? relation.relation }} →</span><strong>{{ relation.object }}</strong></div>
    <dl v-if="Object.keys(relation.qualifiers).length" class="graph-qualifiers"><template v-for="(value, key) in relation.qualifiers" :key="key"><dt>{{ labels[key] ?? key }}</dt><dd>{{ values[value] ?? value }}</dd></template></dl>
    <blockquote>{{ relation.quote }}</blockquote>
    <div class="graph-source"><span>{{ relation.verified ? '已复核' : '原文关联' }}</span><a :href="relation.url" target="_blank" rel="noopener">{{ relation.title }}{{ relation.page ? ` · 第 ${relation.page} 页` : '' }} <ExternalLink :size="13" /></a></div>
  </article>
</template>
