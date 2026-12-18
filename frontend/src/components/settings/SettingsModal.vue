<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Settings2, X, Trash2, Plus, Brain, MapPinned, Server, Cpu, BookOpen } from 'lucide-vue-next'
import * as api from '@/services/api'
import { errorMessage } from '@/services/errors'
import type { RuntimeSettings, XhsCookieStatus } from '@/types'

const emit = defineEmits<{ close: []; saved: [] }>()
const dialog = ref<HTMLDialogElement>()
const settings = ref<RuntimeSettings>()
const address = ref(api.getRuntimeApiBaseUrl())
const busy = ref(false)
const error = ref('')
const saved = ref(false)
const savedCookie = ref('')
const testing = ref(false)
const cookieStatus = ref<XhsCookieStatus>()
const cookieChanged = computed(() => settings.value?.xhs_cookie !== savedCookie.value)
const target = computed(() => address.value.trim().replace(/\/+$/, ''))
const needsLoad = computed(() => !settings.value || target.value !== settings.value.api_base_url)

async function checkCookie() {
  testing.value = true
  cookieStatus.value = undefined
  try {
    cookieStatus.value = await api.testXhsCookie(target.value)
  } catch (e) {
    cookieStatus.value = { valid: false, message: errorMessage(e, '检测失败，请检查后端连接') }
  } finally { testing.value = false }
}

async function configure() {
  busy.value = true
  error.value = ''
  saved.value = false
  try {
    if (!/^https?:\/\//i.test(target.value)) throw new Error('请输入完整的 HTTP 或 HTTPS 地址')
    if (!settings.value || needsLoad.value) {
      settings.value = await api.getRuntimeSettings(target.value)
    } else {
      settings.value = await api.saveRuntimeSettings(settings.value)
      saved.value = true
      emit('saved')
      refreshMemory()
    }
    savedCookie.value = settings.value.xhs_cookie
    cookieStatus.value = undefined
  } catch (e) { error.value = errorMessage(e, '配置请求失败，请检查后端地址') }
  finally { busy.value = false }
}

const user = api.getOrCreateUserId()
const memories = ref<api.UserMemoryItem[]>([])
const memoryBusy = ref(false)
const memoryError = ref('')
const preference = ref('')

async function refreshMemory(action?: () => Promise<{ code: number; msg: string }>) {
  memoryBusy.value = true
  memoryError.value = ''
  try {
    if (action) {
      const result = await action()
      if (result.code !== 200) throw new Error(result.msg)
    }
    memories.value = await api.listUserMemory(user)
  } catch (e) { memoryError.value = errorMessage(e, '暂时无法读取偏好记忆') }
  finally { memoryBusy.value = false }
}

async function add() {
  if (!preference.value || memoryBusy.value) return
  await refreshMemory(() => api.addExplicitMemory(user, preference.value))
  if (!memoryError.value) preference.value = ''
}

function remove(id?: string) {
  if (!id && !confirm('确定清空所有旅行偏好记忆？')) return
  refreshMemory(() => id ? api.deleteMemoryItem(user, id) : api.clearUserMemory(user))
}

onMounted(() => {
  dialog.value?.showModal()
  configure()
  refreshMemory()
})
</script>

<template>
  <dialog ref="dialog" aria-labelledby="settings-title" class="m-auto w-full max-w-2xl rounded-2xl bg-(--surface) shadow-xl backdrop:bg-slate-950/35 backdrop:backdrop-blur-sm"
    @cancel.prevent="$emit('close')" @click.self="$emit('close')">
    <form class="flex max-h-[90dvh] flex-col" autocomplete="off" @input="saved = false" @submit.prevent="configure">
      <div class="flex items-center justify-between border-b px-5 py-3">
        <h2 id="settings-title" class="heading"><Settings2 />工作台设置</h2>
        <button type="button" class="icon-btn" title="关闭" @click="$emit('close')"><X :size="19" /></button>
      </div>
      <div class="min-h-0 space-y-5 overflow-y-auto p-5 sm:p-6">
        <fieldset :disabled="busy || testing">
          <legend class="heading mb-3 text-base"><Server />后端地址</legend>
          <label class="block">API Base URL<input v-model.trim="address" class="field mt-1" type="url" required /></label>
          <p v-if="needsLoad && !busy" class="muted mt-2 text-xs">请先读取该地址的配置，再保存并切换后端。</p>
        </fieldset>
        <template v-if="settings && !needsLoad">
          <fieldset class="grid gap-3 border-t pt-4 sm:grid-cols-2" :disabled="busy">
            <h3 class="heading text-base sm:col-span-2"><Cpu />LLM 配置</h3>
            <label class="sm:col-span-2">API Key<input v-model.trim="settings.openai_api_key" type="password" class="field mt-1" autocomplete="new-password" /></label>
            <label>Base URL<input v-model.trim="settings.openai_base_url" class="field mt-1" type="url" /></label>
            <label>Model<input v-model.trim="settings.openai_model" class="field mt-1" /></label>
          </fieldset>
          <fieldset class="grid gap-3 border-t pt-4 sm:grid-cols-2" :disabled="busy">
            <h3 class="heading text-base sm:col-span-2"><MapPinned />高德地图配置</h3>
            <label>Web 服务 Key<input v-model.trim="settings.vite_amap_web_key" class="field mt-1" type="password" autocomplete="new-password" /></label>
            <label>JS API Key<input v-model.trim="settings.vite_amap_web_js_key" class="field mt-1" type="password" autocomplete="new-password" /></label>
          </fieldset>
          <fieldset class="border-t pt-4" :disabled="busy || testing">
            <h3 class="heading mb-3 text-base"><BookOpen />小红书配置</h3>
            <div class="flex items-end gap-2">
              <label class="min-w-0 flex-1">Cookie<input v-model.trim="settings.xhs_cookie" class="field mt-1" type="password" autocomplete="new-password" /></label>
              <button type="button" class="secondary shrink-0" :disabled="cookieChanged || testing" @click="checkCookie">
                {{ testing ? '检测中…' : '检测 Cookie' }}
              </button>
            </div>
            <p class="mt-2 text-[13px]" role="status" :class="cookieChanged || (cookieStatus && !cookieStatus.valid)
              ? 'text-amber-800 dark:text-amber-300' : cookieStatus ? 'text-emerald-700 dark:text-emerald-300' : 'muted'">
              {{ cookieChanged ? '请先保存设置，再检测新的 Cookie。' : cookieStatus?.message || '未配置时优先使用本地知识库与高德 POI。' }}
            </p>
          </fieldset>
        </template>
        <fieldset v-if="target === api.getRuntimeApiBaseUrl() || saved" class="border-t pt-4" :disabled="memoryBusy || busy">
          <div class="mb-3 flex items-center justify-between">
            <h3 class="heading text-base"><Brain />个人旅行偏好记忆</h3>
            <button type="button" class="danger text-xs" :disabled="!memories.length" @click="remove()">清空</button>
          </div>
          <div class="flex gap-2">
            <input v-model.trim="preference" aria-label="添加偏好" placeholder="例如，不吃辣，喜欢夜游" class="field" @keydown.enter.prevent="add" />
            <button type="button" class="secondary" :disabled="!preference" @click="add"><Plus :size="16" />添加</button>
          </div>
          <p v-if="memoryError" class="warning mt-3" role="alert">{{ memoryError }}</p>
          <p v-else-if="!memories.length" class="muted mt-3 text-xs">{{ memoryBusy ? '加载中…' : '还没有保存偏好' }}</p>
          <ul class="mt-2 divide-y">
            <li v-for="item in memories" :key="item.memory_id" class="flex items-center justify-between gap-3 py-1">
              <span class="wrap-anywhere">{{ item.content }}</span>
              <button type="button" class="icon-btn hover:text-rose-600" title="删除偏好" @click="remove(item.memory_id)"><Trash2 :size="15" /></button>
            </li>
          </ul>
        </fieldset>
      </div>
      <div class="flex items-center justify-end gap-3 border-t px-5 py-4">
        <span role="status" class="mr-auto text-[13px]" :class="error ? 'danger' : 'accent'">{{ error || (saved ? '配置已保存并生效' : '') }}</span>
        <button type="button" class="secondary" @click="$emit('close')">关闭</button>
        <button class="primary" :disabled="busy || testing">{{ busy ? '处理中…' : needsLoad ? '读取配置' : '保存设置' }}</button>
      </div>
    </form>
  </dialog>
</template>
