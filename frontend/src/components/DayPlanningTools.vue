<template>
  <section class="day-tools" aria-label="国内行程检查与重规划">
    <div class="tools-row">
      <strong>国内行程检查</strong>
      <span class="muted">仅提示，由你决定是否调整</span>
      <a-button size="small" :disabled="busy || !available" @click="$emit('check')">检查当天安排</a-button>
    </div>
    <p v-if="!available" class="muted">此历史行程缺少计划编号，请重新生成后使用检查和重规划。</p>
    <div v-if="editing" class="edit-tools">
      <label>首个景点预计到达
        <input type="time" :value="day.start_time || '09:00'" :disabled="busy"
          @change="$emit('start-time', ($event.target as HTMLInputElement).value)" />
      </label>
      <div class="replan-row">
        <a-input v-model:value="instruction" :maxlength="2000" :disabled="busy" placeholder="当天想怎样调整？例如减少步行、增加博物馆" />
        <a-button :disabled="busy || !available || allLocked" @click="$emit('replan', instruction)">重规划当天景点</a-button>
      </div>
      <p class="muted">锁定的景点会保留原位置；只调整当天景点，酒店和餐饮保留。重规划结果点击顶部“保存修改”后写入历史记录。</p>
    </div>
    <p v-if="day.schedule_stale !== false" class="stale-note">当前安排尚未检查，或编辑后需要重新检查。</p>
    <template v-else>
      <div v-for="(warning, index) in day.warnings || []" :key="`${warning.code}-${index}`"
        class="check-note" :class="warning.severity" role="note">{{ warning.message }}</div>
      <p v-if="day.schedule_checked_at" class="muted">查询于 {{ formatTime(day.schedule_checked_at) }} · 开放时间来源：高德地图</p>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import type { DayPlan } from '@/types'
const props = defineProps<{ day: DayPlan; editing: boolean; busy: boolean; available: boolean }>()
defineEmits<{ check: []; replan: [instruction: string]; 'start-time': [value: string] }>()
const instruction = ref('')
const allLocked = computed(() => props.day.attractions.length > 0 && props.day.attractions.every(a => a.locked))
const formatTime = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
</script>

<style scoped>
.day-tools { margin: 16px 0; padding: 16px; border: 1px solid rgba(125, 190, 215, .24); border-radius: 12px; background: rgba(20, 43, 58, .45); }
.tools-row, .replan-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.tools-row strong { color: #d3edf3; }
.muted { color: #9eafb8; font-size: 12px; line-height: 1.7; margin: 8px 0; }
.edit-tools { margin-top: 12px; }
.edit-tools label { display: flex; align-items: center; gap: 12px; font-size: 13px; margin-bottom: 12px; }
input[type=time] { color-scheme: dark; background: #152632; border: 1px solid #547380; border-radius: 6px; color: #f0f7fa; padding: 5px 8px; }
.replan-row :deep(.ant-input) { flex: 1; min-width: 200px; }
.check-note, .stale-note { padding: 8px 10px; margin: 8px 0; border-radius: 6px; font-size: 13px; line-height: 1.7; }
.warning, .stale-note { background: rgba(213, 155, 57, .12); color: #f2cd89; }
.info { background: rgba(100, 155, 190, .1); color: #bfd7e4; }
</style>
