import { computed, ref, shallowRef, toRaw } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/services/api'
import { errorMessage } from '@/services/errors'
import { visitPositions } from '@/utils/tripImpact'
import type {
  KnowledgeGraphData, PlanRevisionSummary, TripHistoryItem, TripPlan, TripPlanResponse, TripTaskEvent,
} from '@/types'

export function clonePlan<T>(plan: T): T {
  try { return structuredClone(toRaw(plan)) }
  catch { return JSON.parse(JSON.stringify(plan)) as T }
}

type Snapshot = { plan: TripPlan; graph: KnowledgeGraphData | null }
type Progress = Pick<TripTaskEvent, 'progress' | 'stage' | 'message'>

function requirePlan(response: TripPlanResponse) {
  if (!response.success || !response.data) throw new Error(response.message || '未能读取行程')
  return response.data
}

export const useTripStore = defineStore('trip', () => {
  const planId = ref('')
  const savedResponse = shallowRef<TripPlanResponse | null>(null)
  const draftPlan = ref<TripPlan | null>(null)
  const graphData = shallowRef<KnowledgeGraphData | null>(null)
  const revision = ref(1)
  const revisions = ref<PlanRevisionSummary[]>([])
  const isEditing = ref(false)
  const undoStack = ref<Snapshot[]>([])
  const redoStack = ref<Snapshot[]>([])
  const selectedDayIndex = ref(0)
  const selectedAttractionKey = ref<string | null>(null)
  const loading = ref(false)
  const saving = ref(false)
  const optimizing = ref(false)
  const busy = computed(() => loading.value || saving.value || optimizing.value)
  const error = ref('')
  const history = ref<TripHistoryItem[]>([])
  const activeTask = ref<Progress | null>(null)
  const isDirty = computed(() => !!draftPlan.value &&
    JSON.stringify(draftPlan.value) !== JSON.stringify(savedResponse.value?.data))
  const canUndo = computed(() => undoStack.value.length > 0)
  const canRedo = computed(() => redoStack.value.length > 0)
  const currentDay = computed(() => draftPlan.value?.days[selectedDayIndex.value] ?? null)
  const visitIndex = computed<ReturnType<typeof visitPositions>>(() =>
    draftPlan.value ? visitPositions(draftPlan.value) : new Map())

  async function loadHistory(limit = 8) {
    error.value = ''
    try { history.value = await api.getTripHistory(limit) }
    catch (e) { error.value = errorMessage(e, '暂时无法读取最近行程') }
  }

  function selectAttraction(dayIndex: number, attractionIndex: number | null) {
    selectedDayIndex.value = dayIndex
    selectedAttractionKey.value = attractionIndex === null ? null : `${dayIndex}:${attractionIndex}`
  }

  function resetDraft() {
    const saved = savedResponse.value
    draftPlan.value = saved?.data ? clonePlan(saved.data) : null
    graphData.value = saved?.graph_data ?? null
    undoStack.value = []
    redoStack.value = []
    isEditing.value = false
    selectAttraction(0, null)
  }

  function setTripResponse(response: TripPlanResponse) {
    requirePlan(response)
    savedResponse.value = clonePlan(response)
    planId.value = response.plan_id ?? ''
    revision.value = response.revision ?? 1
    revisions.value = []
    error.value = ''
    activeTask.value = null
    resetDraft()
  }

  async function run<T>(flag: typeof loading, work: () => Promise<T>) {
    if (busy.value) throw new Error('请等待当前操作完成')
    flag.value = true
    error.value = ''
    try { return await work() }
    catch (e) { error.value = errorMessage(e); throw e }
    finally { flag.value = false }
  }

  function loadPlanById(id: string, signal?: AbortSignal) {
    return run(loading, async () => {
      try {
        const response = await api.resumeTripPlan(id, {
          signal,
          onTaskEvent: ({ progress, stage, message }) => { activeTask.value = { progress, stage, message } },
        })
        signal?.throwIfAborted()
        setTripResponse({ ...response, plan_id: response.plan_id || id })
        await loadRevisions()
      } finally { activeTask.value = null }
    })
  }

  function snapshot(): Snapshot {
    if (!draftPlan.value) throw new Error('请先打开行程')
    return { plan: clonePlan(draftPlan.value), graph: graphData.value }
  }

  function restore({ plan, graph }: Snapshot) {
    draftPlan.value = plan
    graphData.value = graph
    if (!plan.days[selectedDayIndex.value]) selectedDayIndex.value = 0
    isEditing.value = true
    selectedAttractionKey.value = null
  }

  function mutateDraft(change: ((plan: TripPlan) => void) | TripPlan, graph: KnowledgeGraphData | null = null) {
    const previous = snapshot()
    const next = clonePlan(typeof change === 'function' ? previous.plan : change)
    if (typeof change === 'function') change(next)
    undoStack.value.push(previous)
    redoStack.value = []
    restore({ plan: next, graph })
  }

  function move(from: Snapshot[], to: Snapshot[]) {
    const target = from.pop()
    if (target) {
      to.push(snapshot())
      restore(target)
    }
  }

  const undo = () => move(undoStack.value, redoStack.value)
  const redo = () => move(redoStack.value, undoStack.value)

  // Previewing even an old version keeps the current expected_revision for saving.
  function preview(request: (id: string, plan: TripPlan, rev: number) => Promise<TripPlanResponse>,
                   busy = loading) {
    return run(busy, async () => {
      const draft = draftPlan.value
      const base = snapshot().plan
      const id = planId.value
      const rev = revision.value
      const body = JSON.stringify(base)
      const result = await request(id, base, rev)
      if (draft !== draftPlan.value || id !== planId.value || rev !== revision.value ||
        body !== JSON.stringify(draftPlan.value)) throw new Error('草稿已有变化，请重试')
      mutateDraft(requirePlan(result), result.graph_data ?? null)
      return result
    })
  }

  const optimizeDraftRoute = () => preview(api.optimizeTripRoute, optimizing)
  function previewRepair(day: number) {
    return run(loading, async () => {
      const draft = draftPlan.value
      const base = snapshot().plan
      const rev = revision.value
      const id = planId.value
      const proposal = await api.previewTripRepair(id, base, day, rev)
      function ensureCurrent() {
        if (draft !== draftPlan.value || id !== planId.value || rev !== revision.value ||
            proposal.revision !== rev || JSON.stringify(base) !== JSON.stringify(draftPlan.value))
          throw new Error('草稿或版本已有变化，请重新获取建议')
      }
      ensureCurrent()
      return {
        message: proposal.message,
        apply: proposal.data ? () => {
          ensureCurrent()
          mutateDraft(requirePlan(proposal), proposal.graph_data ?? null)
        } : null,
      }
    })
  }
  const checkDraftDay = (day: number) => preview((id, plan, rev) => api.checkTripDay(id, plan, day, rev))
  const checkImpact = (indices: number[]) => preview(async (id, plan, rev) => {
    const result = await api.checkTripImpact(id, plan, indices, rev)
    if (result.revision !== rev || result.plan_id !== id) throw new Error('行程版本已变化，请重新复核')
    return result
  })
  const replanDraftDay = (day: number, instruction: string, onProgress?: (event: TripTaskEvent) => void) =>
    preview((id, plan, rev) => api.replanTripDay(id, plan, day, instruction, rev, onProgress))
  const loadRevisionSnapshot = (rev: number) => preview(id => api.getPlanRevision(id, rev))

  async function loadRevisions() {
    const id = planId.value
    if (!id) return
    try {
      const items = await api.listPlanRevisions(id)
      if (id === planId.value) revisions.value = items
    } catch (e) { error.value = errorMessage(e, '暂时无法获取历史版本') }
  }

  function saveDraft() {
    return run(saving, async () => {
      const saved = savedResponse.value
      const draft = draftPlan.value
      const result = await api.saveTripPlan(planId.value, snapshot().plan, revision.value)
      if (saved !== savedResponse.value) return result
      const next = { ...result, plan_id: result.plan_id || planId.value, revision: result.revision ?? revision.value + 1 }
      if (draft === draftPlan.value) {
        const day = selectedDayIndex.value
        const key = selectedAttractionKey.value
        setTripResponse(next)
        if (next.data?.days[day]) {
          selectedDayIndex.value = day
          selectedAttractionKey.value = key
        }
      } else {
        requirePlan(next)
        savedResponse.value = clonePlan(next)
        revision.value = next.revision
      }
      await loadRevisions()
      return result
    })
  }

  return {
    planId, savedResponse, draftPlan, graphData, revision, revisions, isEditing, undoStack, redoStack,
    selectedDayIndex, selectedAttractionKey, visitIndex, loading, saving, optimizing, busy, error, history, activeTask,
    isDirty, canUndo, canRedo, currentDay, loadHistory, setTripResponse, loadPlanById, mutateDraft,
    undo, redo, resetDraft, selectAttraction, optimizeDraftRoute, checkDraftDay, replanDraftDay,
    saveDraft, loadRevisions, loadRevisionSnapshot, previewRepair, checkImpact,
  }
})
