<script setup lang="ts">
import { ref } from 'vue'
import { useTripStore } from '@/stores/trip'
import { errorMessage } from '@/services/errors'
import WorkbenchDrawer from './WorkbenchDrawer.vue'

const emit = defineEmits<{ close: []; preview: [revision: number] }>()
const trip = useTripStore()
const pending = ref<number>()
const failure = ref('')

async function preview(revision: number) {
  pending.value = revision
  failure.value = ''
  try {
    await trip.loadRevisionSnapshot(revision)
    emit('preview', revision)
  } catch (e) { failure.value = errorMessage(e) }
  finally { pending.value = undefined }
}
</script>

<template>
  <WorkbenchDrawer title="历史版本" @close="emit('close')">
    <div class="space-y-4 overflow-y-auto p-5">
      <p class="muted">预览会将此版本载入草稿，可撤销。点击「保存修改」后才会生成新版本。</p>
      <p v-if="failure" class="warning" role="alert">{{ failure }}</p>
      <div v-if="!trip.revisions.length" class="muted">
        {{ trip.error || '暂无版本记录' }}
        <button class="chip" @click="trip.loadRevisions()">刷新</button>
      </div>
      <article v-for="rev in trip.revisions" :key="rev.revision" class="panel space-y-3 p-4">
        <div class="flex items-center gap-2">
          <strong>v{{ rev.revision }}</strong>
          <span v-if="rev.revision === trip.revision" class="badge">当前版本</span>
          <time class="muted ml-auto text-xs" :datetime="rev.created_at">{{ new Date(rev.created_at).toLocaleString('zh-CN') }}</time>
        </div>
        <p>{{ rev.change_summary || '行程快照' }}</p>
        <button class="secondary" :disabled="trip.busy" @click="preview(rev.revision)">
          {{ pending === rev.revision ? '读取中…' : '预览此版本' }}
        </button>
      </article>
    </div>
  </WorkbenchDrawer>
</template>
