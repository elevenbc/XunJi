<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { CheckCircle2, Search } from 'lucide-vue-next'
import { errorMessage } from '@/services/errors'
import { useKnowledgeStore } from '@/stores/knowledge'
import { sourceLink } from '@/utils/tripDetails'
import type { XhsSearchResponse } from '@/types'

defineEmits<{ 'open-settings': [] }>()
const store = useKnowledgeStore()
const city = ref('')
const keywords = ref('景点')
const preview = ref<XhsSearchResponse>()
const checked = ref<string[]>([])
const error = ref('')
const needsCookie = ref(false)
const summary = ref('')
const busy = computed(() => store.searching || store.importing)
const items = computed(() => preview.value?.items ?? [])
const allSelected = computed(() => checked.value.length === items.value.length)

function reset() {
  preview.value = undefined
  checked.value = []
  error.value = summary.value = ''
  needsCookie.value = false
}
watch([city, keywords], reset)

async function search() {
  if (busy.value || !city.value) return
  reset()
  try {
    preview.value = await store.searchXhs(city.value, keywords.value)
    checked.value = items.value.filter(note => !note.already_imported).map(note => note.note_id)
  } catch (e) {
    error.value = errorMessage(e, '搜索失败，请稍后重试')
    needsCookie.value = (e as { response?: { status?: number } })?.response?.status === 401 ||
      /cookie|认证失败|登录已过期/i.test(error.value)
  }
}

function toggle(id: string) {
  checked.value = checked.value.includes(id) ? checked.value.filter(key => key !== id) : [...checked.value, id]
}

async function ingest() {
  if (!preview.value || !checked.value.length || busy.value) return
  const notes = items.value.filter(note => checked.value.includes(note.note_id))
    .map(({ note_id, title, url, text, fetched_at }) => ({ note_id, title, url, text, fetched_at }))
  summary.value = ''
  try {
    const data = await store.ingestSelected({ city: preview.value.city, keywords: preview.value.keywords, notes })
    for (const note of items.value) {
      if (checked.value.includes(note.note_id)) note.already_imported = true
    }
    checked.value = []
    summary.value = `${data.city} · 已入库 ${data.notes_saved} 篇，新增 POI ${data.pois_saved} 个，顺路组合边 ${data.edges_saved} 条`
  } catch { /* Keep the selection for retry. The store displays the error. */ }
}
</script>

<template>
  <div class="space-y-3">
    <form @submit.prevent="search">
      <fieldset class="space-y-3" :disabled="busy">
        <label class="block">城市<input v-model.trim="city" class="field mt-1" required placeholder="例如，阿勒泰" /></label>
        <label class="block">关键词 <span class="muted text-xs">选填</span>
          <input v-model.trim="keywords" class="field mt-1" placeholder="喀纳斯、美食、避坑" />
        </label>
        <button class="primary w-full" :disabled="!city || busy">
          <Search :size="16" />{{ store.searching ? '正在搜索并读取笔记…' : '搜索候选笔记' }}
        </button>
      </fieldset>
    </form>
    <p v-if="error" role="alert" class="warning space-y-2 wrap-anywhere">
      {{ error }}
      <button v-if="needsCookie" class="block font-medium underline" @click="$emit('open-settings')">打开设置更新 Cookie</button>
    </p>
    <p v-else-if="!preview" class="muted text-xs">搜索仅供预览，确认后只提取勾选的笔记。</p>
    <p v-else-if="!items.length" role="status" class="muted text-sm">没有找到候选笔记，请换个关键词。</p>
    <template v-else>
      <div class="flex justify-between border-t pt-3 text-[13px]">
        <strong>{{ preview.city }} · {{ items.length }} 篇候选</strong>
        <button class="accent" :disabled="busy" @click="checked = allSelected ? [] : items.map(n => n.note_id)">
          {{ allSelected ? '取消全选' : '全选' }}
        </button>
      </div>
      <div class="max-h-[50dvh] space-y-2 overflow-y-auto pr-1">
        <article v-for="note in items" :key="note.note_id" class="space-y-2 rounded-xl border p-3 wrap-anywhere"
          :class="{ 'bg-(--tint)': checked.includes(note.note_id) }">
          <label class="flex cursor-pointer items-start gap-2 font-medium">
            <input type="checkbox" class="mt-1 size-4 shrink-0 accent-teal-600" :value="note.note_id"
              :disabled="busy" :checked="checked.includes(note.note_id)" @change="toggle(note.note_id)" />
            <span>{{ note.title }}</span>
            <span v-if="note.already_imported" class="badge ml-auto shrink-0">已入库</span>
          </label>
          <div class="muted flex flex-wrap items-center gap-2 text-xs">
            <span v-if="note.author">{{ note.author }}</span>
            <span v-if="note.likes || note.likes === 0">{{ note.likes }} 赞</span>
            <a v-if="sourceLink(note.url, 'xhs')" :href="sourceLink(note.url, 'xhs')" target="_blank"
              rel="noopener noreferrer" class="accent ml-auto hover:underline">查看原帖 ↗</a>
          </div>
          <p class="whitespace-pre-wrap text-[13px] leading-relaxed">{{ note.excerpt }}</p>
        </article>
      </div>
      <button class="primary w-full" :disabled="!checked.length || busy" @click="ingest">
        {{ store.importing ? '正在提取景点…' : `将选中的 ${checked.length} 篇提取入库` }}
      </button>
      <p v-if="summary" class="accent flex gap-2 rounded-lg bg-(--tint) p-3 text-[13px]" role="status">
        <CheckCircle2 class="shrink-0" :size="17" />{{ summary }}
      </p>
    </template>
  </div>
</template>
