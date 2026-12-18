<script setup lang="ts">
import { nextTick, onUnmounted, ref, watch } from 'vue'
import { Send, MessagesSquare } from 'lucide-vue-next'
import { useTripStore } from '@/stores/trip'
import { askTrip } from '@/services/api'
import { errorMessage } from '@/services/errors'
import type { ChatMessage } from '@/types'
import WorkbenchDrawer from './WorkbenchDrawer.vue'

const props = defineProps<{ open: boolean }>()
defineEmits<{ close: [] }>()
const trip = useTripStore()
const starters = ['哪天最累？', '有哪些景点必须提前预约？', '预算主要花在哪里？']
const history = ref<ChatMessage[]>([])
const input = ref('')
const pending = ref('')
const error = ref('')
const messages = ref<HTMLElement>()
const controller = new AbortController()
onUnmounted(() => controller.abort())

async function scroll() {
  await nextTick()
  if (messages.value) messages.value.scrollTop = messages.value.scrollHeight
}
watch(() => props.open, scroll)
function clear() {
  history.value = []
  error.value = ''
}

async function send(text: string) {
  const message = text.trim()
  if (!message || pending.value || !trip.draftPlan) return
  input.value = error.value = ''
  pending.value = message
  scroll()
  try {
    const data = await askTrip({ message, trip_plan: trip.draftPlan, history: history.value.slice() }, controller.signal)
    if (!data.success || !data.reply) throw new Error('暂未收到回答，请重试。')
    history.value.push({ role: 'user', content: message }, { role: 'assistant', content: data.reply })
  } catch (e) {
    input.value = message
    error.value = errorMessage(e, '暂时无法连接 AI 伴游，请稍后重试。')
  } finally { pending.value = ''; scroll() }
}
</script>

<template>
  <WorkbenchDrawer v-if="open" title="AI 伴游" @close="$emit('close')">
    <div class="flex items-center justify-between px-5 pt-4 text-xs muted">
      结合当前行程草稿回答
      <button class="chip" :disabled="!!pending" @click="clear">清空历史</button>
    </div>
    <div ref="messages" class="min-h-0 flex-1 space-y-4 overflow-y-auto p-5" role="log">
      <div v-if="!history.length && !pending" class="mt-10 flex flex-col items-start gap-3">
        <MessagesSquare :size="32" class="accent" />
        <p class="text-lg font-semibold">想了解这趟行程的哪些细节？</p>
        <button v-for="question in starters" :key="question" class="chip" @click="send(question)">{{ question }}</button>
      </div>
      <p v-for="(item, index) in history" :key="index" class="w-fit max-w-[90%] rounded-2xl p-3 whitespace-pre-wrap break-words"
        :class="item.role === 'user' ? 'ml-auto bg-teal-700 text-white' : 'bg-(--canvas)'">{{ item.content }}</p>
      <template v-if="pending">
        <p class="ml-auto w-fit max-w-[90%] rounded-2xl bg-teal-700 p-3 break-words text-white">{{ pending }}</p>
        <p class="muted animate-pulse">正在查看你的行程…</p>
      </template>
      <p v-if="error" class="warning" role="alert">{{ error }}</p>
    </div>
    <form class="flex gap-2 border-t p-4" @submit.prevent="send(input)">
      <input v-model="input" class="field" :disabled="!!pending" aria-label="向 AI 伴游提问" placeholder="输入行程问题…" />
      <button class="primary" :disabled="!!pending || !input.trim()" title="发送"><Send :size="17" />发送</button>
    </form>
  </WorkbenchDrawer>
</template>
