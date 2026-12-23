<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import dayjs from 'dayjs'
import {
  MapPin, Minus, Plus, X, TrainFront, BedDouble, Sparkles, CalendarDays, ArrowRight, ChevronDown,
  Landmark, Utensils, Building2, Mountain, UsersRound, Footprints, MoonStar, Compass, SlidersHorizontal,
} from 'lucide-vue-next'
import type { CityStay, TripFormData } from '@/types'

const emit = defineEmits<{ generate: [payload: TripFormData] }>()
const regions = ['新疆', '云南', '川西', '青海', '西藏', '海南', '甘肃', '广西', '黑龙江', '贵州', '内蒙古', '福建']
const popular = ['北京', '西安', '成都', '杭州', '上海', '南京', '重庆', '苏州', '厦门', '长沙']
const transport = ['公共交通', '自驾', '步行优先', '打车/网约车']
const hotels = ['舒适型酒店', '经济型酒店', '高端酒店', '特色民宿']
const interests = [
  ['历史文化', Landmark], ['地道美食', Utensils], ['博物馆/展馆', Building2], ['自然风光', Mountain],
  ['亲子休闲', UsersRound], ['城市漫步', Footprints], ['夜景打卡', MoonStar], ['小众避坑', Compass],
] as const
const stays = ref<CityStay[]>([{ city: '', days: 3 }])
const modes = ['单城市', '多城市', '省域环线'] as const
type Mode = typeof modes[number]
const mode = ref<Mode>('单城市')
const multi = computed(() => mode.value === '多城市')
const regional = computed(() => mode.value === '省域环线')
const region = ref<CityStay>({ city: '', days: 3 })
const activeIndex = ref(0)
const destinations = computed(() => regional.value ? [region.value] : multi.value ? stays.value : stays.value.slice(0, 1))
const total = computed(() => destinations.value.reduce((sum, stay) => sum + stay.days, 0))
const today = dayjs().format('YYYY-MM-DD')
const start = ref(today)
const end = computed(() => start.value ? dayjs(start.value).add(total.value - 1, 'day').format('YYYY-MM-DD') : '')
const transportation = ref(transport[0])
const mealMinutes = ref(45)
const restMinutes = ref(15)
const maxDriving = ref<number | ''>('')
const maxDay = ref<number | ''>('')
const accommodation = ref(hotels[0])
const preferences = ref<string[]>([])
const extra = ref('')
const compareRoutes = ref(false)
const accessMode = ref<'full' | 'visits'>('full')
const access = ref({ origin: '', destination: '' })
const firstArrival = ref('')
const sides = ['origin', 'destination'] as const
watch(() => destinations.value[0]?.city, () => { access.value.origin = '' })
watch(() => destinations.value[destinations.value.length - 1]?.city, () => { access.value.destination = '' })
const hubs: Record<string, string[]> = {
  北京: ['北京南站', '北京西站', '北京首都国际机场', '北京大兴国际机场'],
  上海: ['上海虹桥站', '上海站', '上海浦东国际机场', '上海虹桥国际机场'],
  成都: ['成都东站', '成都天府国际机场', '成都双流国际机场'],
  杭州: ['杭州东站', '杭州萧山国际机场'],
  西安: ['西安北站', '西安咸阳国际机场'],
  重庆: ['重庆北站', '重庆江北国际机场'],
  新疆: ['乌鲁木齐站', '乌鲁木齐站北广场', '乌鲁木齐天山国际机场'],
  云南: ['昆明南站', '昆明长水国际机场', '西双版纳嘎洒国际机场'],
  广西: ['南宁东站', '南宁吴圩国际机场'],
}
function suggestions(side: typeof sides[number]) {
  const city = destinations.value[side === 'origin' ? 0 : destinations.value.length - 1]?.city
  return hubs[city?.trim().replace(/[市省]$/, '')] || []
}

function addCity() {
  if (total.value >= 30) return
  stays.value.push({ city: '', days: Math.min(2, 30 - total.value) })
  activeIndex.value = stays.value.length - 1
}

function switchMode(next: Mode) {
  mode.value = next
  activeIndex.value = 0
  if (multi.value && stays.value.length === 1) addCity()
}

function removeCity(index: number) {
  stays.value.splice(index, 1)
  activeIndex.value = 0
  if (stays.value.length === 1) mode.value = '单城市'
}

function pick(city: string) {
  if (multi.value && destinations.value.some(stay => stay.city === city)) return
  const blank = destinations.value.findIndex(stay => !stay.city)
  if (multi.value && blank < 0) {
    if (total.value >= 30) return
    addCity()
  }
  const index = blank < 0 ? activeIndex.value : blank
  destinations.value[index].city = city
}

function togglePreference(item: string) {
  preferences.value = preferences.value.includes(item)
    ? preferences.value.filter(value => value !== item)
    : [...preferences.value, item]
}

function submit() {
  emit('generate', {
    access: accessMode.value === 'visits' ? { mode: 'visits' } : { mode: 'full', ...access.value },
    flexible_start: !firstArrival.value,
    ...(firstArrival.value ? { first_arrival: firstArrival.value } : {}),
    ...(compareRoutes.value ? { compare_routes: true } : {}),
    scope: regional.value ? 'province' : 'auto',
    route_mode: regional.value ? 'regional_loop' : multi.value ? 'strict_stays' : 'auto',
    city: destinations.value[0].city,
    cities: destinations.value.map(({ city, days }) => ({ city, days })),
    start_date: start.value, end_date: end.value, travel_days: total.value,
    transportation: transportation.value, accommodation: accommodation.value,
    ...(mealMinutes.value !== 45 || restMinutes.value !== 15 || maxDriving.value || maxDay.value
      ? { timing: { meal_minutes: mealMinutes.value, rest_minutes: restMinutes.value,
        max_driving_minutes: transportation.value === '自驾' && maxDriving.value || null,
        max_day_minutes: maxDay.value || null } } : {}),
    preferences: [...preferences.value], free_text_input: extra.value, language: 'zh',
  })
}
</script>

<template>
  <form class="panel space-y-5" @submit.prevent="submit">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="heading"><SlidersHorizontal />行程设置</h2>
      <div class="flex rounded-lg bg-slate-100 p-1 dark:bg-slate-800">
        <button v-for="option in modes" :key="option" type="button" :aria-pressed="mode === option"
          class="rounded-md px-3 py-1 text-[13px] font-medium muted aria-pressed:bg-(--surface) aria-pressed:text-(--accent) aria-pressed:shadow-sm"
          @click="switchMode(option)">{{ option }}</button>
      </div>
    </div>
    <div>
      <div class="label flex items-center justify-between">
        <label for="city-0">{{ regional ? '省份或片区与总天数' : '目的地与停留天数' }}</label>
        <button v-if="multi" class="accent flex items-center gap-1 text-xs" :disabled="total >= 30" type="button" @click="addCity">
          <Plus :size="15" />添加城市
        </button>
      </div>
      <div v-for="(stay, i) in destinations" :key="i" class="mb-2 flex items-center gap-2 sm:gap-3">
        <div class="relative min-w-0 flex-1">
          <MapPin class="accent absolute top-3 left-3" :size="17" />
          <input :id="'city-' + i" v-model.trim="stay.city" required pattern=".*\S.*" class="field pl-10"
            :aria-label="'目的地 ' + (i+1)" :placeholder="regional ? '输入国内省份或片区，如新疆、云南、川西' : '输入国内城市，如西安'" @focus="activeIndex = i" />
        </div>
        <div class="flex h-10 items-center rounded-lg border">
          <button type="button" class="icon-btn" :disabled="stay.days <= 1" :aria-label="'减少第' + (i+1) + '站天数'" @click="stay.days--"><Minus :size="16" /></button>
          <span class="w-11 text-center font-medium tabular-nums">{{ stay.days }} 天</span>
          <button type="button" class="icon-btn" :disabled="(!regional && stay.days >= 15) || total >= 30" :aria-label="'增加第' + (i+1) + '站天数'" @click="stay.days++"><Plus :size="16" /></button>
        </div>
        <button v-if="multi" type="button" class="icon-btn w-6" :aria-label="'移除第' + (i+1) + '站'" @click="removeCity(i)"><X :size="16" /></button>
      </div>
      <div class="mt-3 flex flex-wrap items-center gap-1.5">
        <span class="muted mr-1 text-xs">热门</span>
        <button v-for="city in (regional ? regions : popular)" :key="city" type="button" :aria-pressed="destinations.some(stay => stay.city === city)"
          class="chip rounded-full border-transparent bg-slate-100 px-2.5 py-1 text-xs dark:bg-slate-800" @click="pick(city)">{{ city }}</button>
      </div>
      <p v-if="total > 30" role="alert" class="danger mt-2 text-xs">行程超过 30 天，请减少停留天数。</p>
      <p v-else-if="regional" class="muted mt-2 text-xs leading-5">省域模式只需填总天数，在下方备注写出想去的景点、起终点和玩法，寻迹将结合攻略自动拆解环线</p>
      <p v-else-if="multi" class="muted mt-2 text-xs">按列表顺序游览，每站最多 15 天，全程最多 30 天。</p>
    </div>
    <div class="grid grid-cols-2 items-end gap-3 sm:gap-5">
      <label class="min-w-0"><span class="label">出发日期</span>
        <span class="relative block">
          <CalendarDays :size="17" class="muted pointer-events-none absolute top-3 left-3 hidden sm:block" />
          <input v-model="start" type="date" required :min="today" class="field h-10 px-2 sm:pl-10" />
        </span>
      </label>
      <div>
        <div class="label flex flex-wrap justify-between">结束日期 <span class="accent text-[13px]">共 {{ total }} 天</span></div>
        <div class="flex h-10 items-center gap-2 rounded-lg border bg-(--canvas) px-3 muted">
          <ArrowRight :size="16" class="hidden sm:inline" />{{ end || '自动计算' }}
        </div>
      </div>
      <label><span class="label">交通方式</span>
        <span class="relative block">
          <TrainFront class="muted pointer-events-none absolute top-3 left-3 hidden sm:block" :size="17" />
          <select v-model="transportation" class="field appearance-none pr-6 sm:pl-10">
            <option v-for="value in transport" :key="value">{{ value }}</option>
          </select>
          <ChevronDown :size="16" class="muted pointer-events-none absolute top-3 right-2" />
        </span>
      </label>
      <label><span class="label">住宿偏好</span>
        <span class="relative block">
          <BedDouble class="muted pointer-events-none absolute top-3 left-3 hidden sm:block" :size="17" />
          <select v-model="accommodation" class="field appearance-none pr-6 sm:pl-10">
            <option v-for="value in hotels" :key="value">{{ value }}</option>
          </select>
          <ChevronDown :size="16" class="muted pointer-events-none absolute top-3 right-2" />
        </span>
      </label>
    </div>
    <details class="rounded-lg border bg-(--canvas) p-3 text-[13px]">
      <summary class="cursor-pointer font-medium">首末日接驳 · {{ accessMode === 'visits' ? '仅游览范围' : '选填' }}</summary>
      <div class="my-3 flex flex-wrap gap-4">
        <label><input v-model="accessMode" type="radio" value="full" /> 含往返接驳</label>
        <label><input v-model="accessMode" type="radio" value="visits" /> 从首个景点到最后一个景点</label>
      </div>
      <template v-if="accessMode === 'full'">
        <p class="muted">可先留空，待车票或航班确定后在行程中补选。已填写的地点优先于备注。</p>
        <div v-for="side in sides" :key="side" class="mt-3">
          <label>{{ side === 'origin' ? '首日出发点' : '末日返程点' }}
            <input v-model.trim="access[side]" class="field" maxlength="160" placeholder="具体车站、机场、酒店或地址" />
          </label>
          <div class="mt-1 flex flex-wrap gap-1">
            <button v-for="name in suggestions(side)" :key="name" type="button" class="chip px-2 py-1"
              :aria-pressed="access[side] === name" @click="access[side] = access[side] === name ? '' : name">{{ name }}</button>
          </div>
        </div>
      </template>
      <p v-else class="muted">不计首个景点前及最后一个景点后的交通，仍核对途中住宿接驳。</p>
    </details>
    <details class="rounded-lg border bg-(--canvas) p-3 text-[13px]">
      <summary class="cursor-pointer font-medium">时间与休息偏好 · 选填</summary>
      <label class="mt-3 block">固定每日首站抵达时间
        <input v-model="firstArrival" type="time" class="field" />
      </label>
      <p class="muted mt-1">留空时默认 09:00，可按开门时间延后至多 90 分钟。保留已锁定的时间与预约。</p>
      <div class="mt-3 grid grid-cols-2 gap-3">
        <label>每餐预留（分钟）
          <input v-model.number="mealMinutes" class="field" type="number" min="0" max="180" required />
        </label>
        <label>每日总时长上限（分钟）
          <input v-model.number="maxDay" class="field" type="number" min="1" max="1440" placeholder="不限制" />
        </label>
        <template v-if="transportation === '自驾'">
          <label>长途休息（分钟）
            <input v-model.number="restMinutes" class="field" type="number" min="0" max="120" required />
          </label>
          <label>每日驾驶上限（分钟）
            <input v-model.number="maxDriving" class="field" type="number" min="1" max="1440" placeholder="不限制" />
          </label>
        </template>
      </div>
    </details>
    <fieldset>
      <legend class="label">旅行偏好 <span class="muted ml-1 text-xs font-normal">可多选</span></legend>
      <div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <button v-for="[item, icon] in interests" :key="item" type="button" class="chip gap-1.5 px-1 py-2"
          :aria-pressed="preferences.includes(item)" @click="togglePreference(item)">
          <component :is="icon" :size="15" />{{ item }}
        </button>
      </div>
    </fieldset>
    <label class="block">
      <span class="label">核心备注与补充要求 <span class="muted ml-1 text-xs font-normal">选填 · 优先安排</span></span>
      <textarea v-model.trim="extra" rows="2" class="field resize-y" placeholder="例如，喀纳斯是重点，想深度玩两天。带父母出行，尽量少走路…" />
    </label>
    <label class="flex cursor-pointer items-start gap-3 rounded-xl border p-3">
      <input v-model="compareRoutes" type="checkbox" class="mt-1 size-4 accent-teal-600" />
      <span><strong>比较两条路线</strong>
        <span class="muted mt-1 block text-xs">额外尝试一条轻松路线，会增加等待时间和模型用量。有合适的备选时由你确认。</span>
      </span>
    </label>
    <button class="primary w-full gap-2.5 py-3 text-[15px] font-semibold" :disabled="total > 30"><Sparkles :size="18" />生成可执行行程</button>
  </form>
</template>
