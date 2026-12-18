<script setup lang="ts">
import { computed } from 'vue'
import { ExternalLink } from 'lucide-vue-next'
import type { SourceReference } from '@/types'
import { sourceLink, sourceNames } from '@/utils/tripDetails'

const props = defineProps<{ sources: SourceReference[] }>()
const rows = computed(() => props.sources.map(source => ({
  ...source, href: sourceLink(source.url, source.kind), date: source.fetched_at?.slice(0, 10),
})))
const colors = {
  xhs: 'bg-[#fff1f2] text-[#e11d48] dark:bg-rose-950/60 dark:text-rose-300',
  amap: 'bg-sky-50 text-sky-700 dark:bg-sky-950/60 dark:text-sky-300',
  note: 'bg-(--tint) text-(--accent)',
}
</script>

<template>
  <ul class="divide-y text-xs">
    <li v-for="(row, i) in rows" :key="i" class="space-y-1 py-2 last:pb-0">
      <div class="flex items-center gap-2">
        <span class="badge shrink-0" :class="colors[row.kind]">{{ sourceNames[row.kind] }}</span>
        <span class="truncate font-medium" :title="row.title">{{ row.title }}</span>
      </div>
      <div v-if="row.date || row.href" class="flex items-center gap-2">
        <time v-if="row.date" class="muted tabular-nums">{{ row.date }}</time>
        <a v-if="row.href" class="accent ml-auto inline-flex items-center gap-1 py-1 hover:underline"
          :href="row.href" :title="row.title" target="_blank" rel="noopener noreferrer" @click.stop>
          {{ row.kind === 'amap' ? '高德详情' : '查看原帖' }}<ExternalLink :size="12" />
        </a>
      </div>
    </li>
  </ul>
</template>
