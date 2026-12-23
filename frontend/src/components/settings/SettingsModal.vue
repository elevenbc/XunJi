<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import {
  Settings2, X, Trash2, Plus, Brain, MapPinned, Server, Cpu, BookOpen, QrCode, ClipboardPaste, LoaderCircle,
} from 'lucide-vue-next'
import * as api from '@/services/api'
import { errorMessage } from '@/services/errors'
import type { RuntimeSettings, XhsCookieStatus, XhsLoginStatus } from '@/types'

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
const login = ref<XhsLoginStatus>()
const cancelling = ref(false)
const importing = ref(false)
const showPaste = ref(false)
const pasteText = ref('')
const cookieBusy = computed(() => testing.value || importing.value || !!login.value)
let pollTimer: ReturnType<typeof setTimeout> | undefined
let loginRequest = 0
let closed = false

function hidePaste() {
  showPaste.value = false
  pasteText.value = ''
}

function applyCookie(masked: string | undefined, valid: boolean, message: string) {
  if (!settings.value || closed) return
  settings.value.xhs_cookie = savedCookie.value = masked ?? ''
  cookieStatus.value = { valid, message }
  hidePaste()
  emit('saved')
}

function stopPolling() {
  clearTimeout(pollTimer)
  loginRequest++
}

function dismissLogin() {
  // 关闭弹窗后不再有轮询接收结果，避免未完成的扫码覆盖下一次设置。
  void api.cancelXhsLogin(target.value).catch(() => { /* 后端超时后也会自动关闭窗口 */ })
}

async function requestLogin(action: 'start' | 'status' | 'cancel' | 'retry', switchAccount = false) {
  stopPolling()
  const request = loginRequest
  if (action === 'start') {
    hidePaste()
    cookieStatus.value = undefined
    login.value = { session_id: '', status: 'launching', message: '正在打开本机浏览器…' }
  }
  cancelling.value = action === 'cancel'
  const sessionId = login.value?.session_id ?? ''
  if (action === 'retry' && login.value) {
    login.value = { ...login.value, can_retry: false, status: 'verifying', message: '正在重新验证…' }
  }
  const send = {
    start: api.startXhsLogin,
    status: api.getXhsLoginStatus,
    retry: (url: string) => api.retryXhsLogin(sessionId, url),
    cancel: api.cancelXhsLogin,
  }[action]
  try {
    const result = action === 'start' && switchAccount
      ? await api.startXhsLogin(target.value, true)
      : await send(target.value)
    const active = ['launching', 'waiting_login', 'verifying'].includes(result.status)
    if (closed && action === 'start' && active) dismissLogin()
    if (request !== loginRequest) return
    if (active) {
      login.value = result
      pollTimer = setTimeout(() => requestLogin('status'), 1500)
      return
    }
    login.value = undefined
    if (result.status === 'completed') {
      applyCookie(result.settings?.xhs_cookie, true, result.message)
    } else {
      cookieStatus.value = { valid: false, message: result.message || '登录会话已结束，请重新扫码。' }
    }
  } catch (e) {
    if (request !== loginRequest) return
    login.value = undefined
    cookieStatus.value = { valid: false, message: errorMessage(e, '无法连接登录服务，请检查后端连接后重试。') }
  } finally {
    if (request === loginRequest) cancelling.value = false
  }
}

function cleanup() {
  if (closed) return
  closed = true
  stopPolling()
  if (login.value?.session_id && !cancelling.value) dismissLogin()
  hidePaste()
}

function close() {
  cleanup()
  emit('close')
}

onBeforeUnmount(cleanup)

async function importCookie(raw?: string) {
  importing.value = true
  cookieStatus.value = undefined
  try {
    if (raw === undefined) {
      try { raw = await navigator.clipboard?.readText() } catch { /* 浏览器未授权时允许手动粘贴 */ }
    }
    if (closed) return
    if (!raw?.trim()) {
      showPaste.value = true
      return
    }
    const result = await api.importXhsCookie(raw, target.value)
    if (!result.success) throw new Error(result.message)
    applyCookie(result.data?.xhs_cookie, result.valid, result.message)
  } catch (e) {
    showPaste.value = true
    cookieStatus.value = { valid: false, message: errorMessage(e, '导入失败，请检查后端连接或手动粘贴。') }
  } finally { importing.value = false }
}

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
  if (busy.value || cookieBusy.value) return
  busy.value = true
  error.value = ''
  saved.value = false
  try {
    if (!/^https?:\/\//i.test(target.value)) throw new Error('请输入完整的 HTTP 或 HTTPS 地址')
    if (!settings.value || needsLoad.value) {
      hidePaste()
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
    @cancel.prevent="close" @click.self="close">
    <form class="flex max-h-[90dvh] flex-col" autocomplete="off" @input="saved = false" @submit.prevent="configure">
      <div class="flex items-center justify-between border-b px-5 py-3">
        <h2 id="settings-title" class="heading"><Settings2 />工作台设置</h2>
        <button type="button" class="icon-btn" title="关闭" @click="close"><X :size="19" /></button>
      </div>
      <div class="min-h-0 space-y-5 overflow-y-auto p-5 sm:p-6">
        <fieldset :disabled="busy || cookieBusy">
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
          <fieldset class="border-t pt-4" :disabled="busy">
            <h3 class="heading mb-3 text-base"><BookOpen />小红书配置</h3>
            <label class="block">Cookie
              <input v-model.trim="settings.xhs_cookie" :disabled="cookieBusy" class="field mt-1" type="password"
                autocomplete="new-password" @input="cookieStatus = undefined" />
            </label>
            <div class="mt-3 flex flex-wrap gap-2 text-[13px]">
              <button type="button" class="primary min-h-9 px-3" :disabled="cookieBusy" @click="requestLogin('start')">
                <QrCode :size="16" />一键扫码更新
              </button>
              <button type="button" class="secondary min-h-9" :disabled="cookieBusy" @click="requestLogin('start', true)">
                扫码切换账号
              </button>
              <button type="button" class="secondary min-h-9" :disabled="cookieBusy" @click="importCookie()">
                <ClipboardPaste :size="16" />{{ importing ? '正在导入…' : '剪贴板智能导入' }}
              </button>
              <button type="button" class="secondary min-h-9" :disabled="cookieChanged || cookieBusy" @click="checkCookie">
                {{ testing ? '检测中…' : '检测 Cookie' }}
              </button>
            </div>
            <p class="muted mt-2 text-xs">更新会沿用原浏览器登录状态。换号请选择「扫码切换账号」，新账号验证通过后自动保存。</p>
            <div v-if="login" class="mt-3 flex items-center gap-2 rounded-lg bg-(--tint) p-3 text-[13px]">
              <LoaderCircle v-if="!login.can_retry" :size="16" class="accent shrink-0 animate-spin" aria-hidden="true" />
              <span role="status" class="flex-1">{{ cancelling ? '正在取消登录…' : login.message }}</span>
              <button v-if="login.can_retry" type="button" class="primary min-h-8 px-2 py-1" :disabled="cancelling"
                @click="requestLogin('retry')">重新验证</button>
              <button type="button" class="secondary min-h-8 px-2 py-1" :disabled="cancelling || !login.session_id"
                @click="requestLogin('cancel')">取消登录</button>
            </div>
            <div v-if="showPaste" class="mt-3 rounded-lg bg-(--tint) p-3">
              <textarea v-model="pasteText" class="field resize-y" rows="3" spellcheck="false" autocomplete="off"
                aria-label="粘贴 Cookie 原文" placeholder="粘贴 Copy as cURL / 请求头 / JSON / Cookie 原文" :disabled="cookieBusy" />
              <div class="mt-2 flex justify-end gap-2 text-[13px]">
                <button type="button" class="secondary min-h-8 py-1" :disabled="cookieBusy" @click="hidePaste">收起</button>
                <button type="button" class="primary min-h-8 py-1" :disabled="cookieBusy || !pasteText.trim()"
                  @click="importCookie(pasteText)">识别并更新</button>
              </div>
            </div>
            <p v-if="!login" class="mt-2 text-[13px]" role="status" :class="cookieChanged || (cookieStatus && !cookieStatus.valid)
              ? 'text-amber-800 dark:text-amber-300' : cookieStatus ? 'text-emerald-700 dark:text-emerald-300' : 'muted'">
              {{ cookieStatus?.message || (cookieChanged ? '请先保存设置，再检测新的 Cookie。' : '未配置时优先使用本地知识库与高德 POI。') }}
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
        <button type="button" class="secondary" @click="close">关闭</button>
        <button class="primary" :disabled="busy || cookieBusy">{{ busy ? '处理中…' : needsLoad ? '读取配置' : '保存设置' }}</button>
      </div>
    </form>
  </dialog>
</template>
