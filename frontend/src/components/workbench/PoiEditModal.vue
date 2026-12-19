<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { MapPin, Search, X } from 'lucide-vue-next'
import { searchPois } from '@/services/api'
import { domesticPosition } from '@/utils/tripDetails'
import type { Attraction, DayPlan, Hotel, POIInfo, SourceReference } from '@/types'
import type { DayEdit } from './dayEdits'

const props = defineProps<{
  day: DayPlan
  city: string
  mode: 'add-stop' | 'edit-stop' | 'edit-hotel'
  index?: number
}>()
const emit = defineEmits<{ close: []; confirm: [edit: DayEdit] }>()
const dialog = ref<HTMLDialogElement>()
onMounted(() => dialog.value?.showModal())

const hotelMode = props.mode === 'edit-hotel'
const title = { 'edit-hotel': '更换住宿', 'edit-stop': '编辑/纠偏景点', 'add-stop': '添加景点' }[props.mode]
const stop = props.mode === 'edit-stop' ? props.day.attractions[props.index!] : undefined
const hotel = hotelMode ? props.day.hotel : null
const original = stop ?? hotel
const query = ref(hotelMode ? (props.day.overnight_zone || props.city) + ' 酒店'
  : stop ? ((props.day.zone || props.city) + ' ' + stop.name).trim() : '')
const city = ref(props.city)
const limited = ref(false)
const pending = ref(false)
const results = ref<POIInfo[]>([])
const status = ref('')
const error = ref('')
const selected = ref<POIInfo>()
const form = reactive({
  name: original?.name ?? '', address: original?.address ?? '',
  longitude: original?.location?.longitude ?? '', latitude: original?.location?.latitude ?? '',
  category: stop?.category ?? '景点', duration: stop?.visit_duration ?? 60, price: stop?.ticket_price ?? 0,
  description: stop?.description ?? '', reserve: stop?.reservation_required ?? false, tips: stop?.reservation_tips ?? '',
  accommodation: props.day.accommodation, cost: hotel?.estimated_cost ?? props.day.accommodation_cost ?? 0,
})
const matched = computed(() => {
  const source = selected.value ?? original
  return source && source.name === form.name && source.location?.longitude === form.longitude &&
    source.location?.latitude === form.latitude
})

async function search() {
  if (!query.value || pending.value) return
  pending.value = true
  status.value = ''
  results.value = []
  try {
    results.value = await searchPois(query.value, city.value, limited.value)
    if (!results.value.length) status.value = '未找到地点。可更换关键词、取消城市限制或手动填写。'
  } catch {
    status.value = '暂时无法搜索，请检查高德服务配置或手动填写。'
  } finally { pending.value = false }
}

function choose(hit?: POIInfo) {
  selected.value = hit
  form.name = hit?.name ?? ''
  form.address = hit?.address ?? ''
  form.longitude = hit?.location.longitude ?? ''
  form.latitude = hit?.location.latitude ?? ''
  if (hit && !stop && !hotelMode && hit.type) form.category = hit.type.split(';')[0]
  results.value = []
  status.value = error.value = ''
}

function submit() {
  const { name, longitude, latitude, address } = form
  if (!hotelMode && !name) {
    error.value = '请填写景点名称。'
    return
  }
  let location
  if (!hotelMode || (name && (longitude !== '' || latitude !== ''))) {
    if (typeof longitude !== 'number' || typeof latitude !== 'number' || !domesticPosition(longitude, latitude)) {
      error.value = '请填写完整的国内坐标，经度 72–136，纬度 3–54。'
      return
    }
    location = { longitude, latitude }
  }
  const hit = matched.value && selected.value
  const poi_id = matched.value ? selected.value?.id ?? original?.poi_id ?? '' : ''
  const sources: SourceReference[] = hit && hit.id ? [{
    kind: 'amap', title: '高德地图 · ' + hit.name, url: 'https://www.amap.com/detail/' + hit.id,
    fetched_at: new Date().toISOString(),
  }] : matched.value ? original?.sources ?? [] : []
  if (hotelMode) {
    const stay: Hotel | null = name ? {
      price_range: '', type: '', rating: '', distance: '',
      ...(!selected.value && name === hotel?.name ? hotel : {}),
      name, address, location, poi_id, sources, estimated_cost: form.cost,
    } : null
    emit('confirm', { type: 'update-hotel', hotel: stay, accommodation: form.accommodation, accommodation_cost: form.cost })
    return
  }
  if (!location) return
  const patch: Attraction = {
    name, address, location, poi_id, sources, category: form.category, description: form.description,
    visit_duration: form.duration, ticket_price: form.price, reservation_required: form.reserve, reservation_tips: form.tips,
  }
  if (stop) emit('confirm', { type: 'update-stop', index: props.index!, patch })
  else emit('confirm', { type: 'add-stop', stop: patch })
}
</script>

<template>
  <dialog ref="dialog" :aria-label="title" @cancel.prevent="emit('close')" @click.self="emit('close')"
    class="m-auto max-h-[92dvh] w-[calc(100%-1.5rem)] max-w-xl rounded-2xl bg-(--surface) shadow-2xl backdrop:bg-slate-950/45">
    <div class="flex max-h-[92dvh] flex-col text-sm">
      <header class="flex items-center justify-between border-b px-5 py-3">
        <h2 class="heading"><MapPin />{{ title }}</h2>
        <button class="icon-btn" title="关闭" @click="emit('close')"><X :size="18" /></button>
      </header>
      <div class="space-y-4 overflow-y-auto overscroll-contain p-4 sm:p-5">
        <form class="space-y-2 rounded-xl bg-(--canvas) p-3" @submit.prevent="search">
          <strong>{{ stop ? '高德搜索重定位 / 纠偏' : '高德地点搜索' }}</strong>
          <div class="flex gap-2">
            <input v-model.trim="query" class="field" aria-label="地点关键词" placeholder="输入景点、片区或酒店名称" autofocus />
            <button class="primary" :disabled="pending || !query"><Search :size="16" />{{ pending ? '搜索中' : '搜索' }}</button>
          </div>
          <div class="flex flex-wrap items-center gap-3 text-xs">
            <input v-model.trim="city" class="field min-h-8 w-32 py-1" aria-label="搜索城市" placeholder="不限城市" />
            <label class="flex items-center gap-2"><input v-model="limited" type="checkbox" />仅限当前城市</label>
          </div>
          <p v-if="status" role="status" class="muted text-xs">{{ status }}</p>
          <ul v-if="results.length" class="max-h-44 divide-y overflow-auto rounded-lg bg-(--surface)">
            <li v-for="(hit, i) in results" :key="hit.id || i">
              <button class="w-full px-3 py-2 text-left hover:bg-(--tint)" type="button" @click="choose(hit)">
                <strong class="accent">{{ hit.name }}</strong>
                <span class="muted ml-2 text-xs">{{ hit.cityname }} {{ hit.adname }}</span>
                <span class="muted block text-xs">{{ hit.address }} · {{ hit.location.longitude }}, {{ hit.location.latitude }}</span>
              </button>
            </li>
          </ul>
        </form>
        <form id="poi-edit" class="grid grid-cols-2 gap-3 text-[13px]" @submit.prevent="submit">
          <label class="col-span-2">{{ hotelMode ? '酒店名称（留空仅安排区域）' : '景点名称' }}
            <input v-model.trim="form.name" class="field" :required="!hotelMode" />
          </label>
          <template v-if="!hotelMode || form.name">
            <label class="col-span-2">地址<input v-model.trim="form.address" class="field" /></label>
            <label>经度<input v-model.number="form.longitude" class="field" type="number" step="any" min="72" max="136" :required="!hotelMode" placeholder="72–136" /></label>
            <label>纬度<input v-model.number="form.latitude" class="field" type="number" step="any" min="3" max="54" :required="!hotelMode" placeholder="3–54" /></label>
          </template>
          <span v-if="selected && matched" class="badge col-span-2 w-fit">已选高德地点 · {{ selected.name }}</span>
          <template v-if="hotelMode">
            <button v-if="form.name" type="button" class="accent col-span-2 text-left" @click="choose()">清空具体酒店</button>
            <label class="col-span-2">住宿区域与说明<input v-model.trim="form.accommodation" class="field" placeholder="例如，住喀纳斯老村" /></label>
            <label class="col-span-2">每晚预估费用（¥）<input v-model.number="form.cost" class="field" type="number" min="0" step="0.01" required /></label>
          </template>
          <template v-else>
            <label class="col-span-2">类别<input v-model.trim="form.category" class="field" /></label>
            <label>游览时长（分钟）<input v-model.number="form.duration" class="field" type="number" min="1" max="1440" required /></label>
            <label>门票（¥）<input v-model.number="form.price" class="field" type="number" min="0" step="0.01" required /></label>
            <label class="col-span-2">游玩说明<textarea v-model.trim="form.description" rows="3" class="field" /></label>
            <label class="flex items-center gap-2"><input v-model="form.reserve" type="checkbox" />需预约</label>
            <label class="col-span-2">预约提示<input v-model.trim="form.tips" class="field" /></label>
          </template>
        </form>
      </div>
      <footer class="flex flex-wrap items-center justify-end gap-2 border-t px-5 py-3">
        <span v-if="error" role="alert" class="danger mr-auto text-xs">{{ error }}</span>
        <button class="secondary" @click="emit('close')">取消</button>
        <button class="primary" type="submit" form="poi-edit">{{ mode === 'add-stop' ? '加入当天' : '确认修改' }}</button>
      </footer>
    </div>
  </dialog>
</template>
