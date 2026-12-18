import { ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/services/api'
import { errorMessage } from '@/services/errors'
import type {
  CityKnowledgeGraphData, GuideImportRequest, KnowledgeCityDetail, KnowledgeCitySummary, KnowledgeFilters,
  GuideImportResponse, XhsIngestRequest,
} from '@/types'

export const useKnowledgeStore = defineStore('knowledge', () => {
  const cities = ref<KnowledgeCitySummary[]>([])
  const selectedCity = ref('')
  const cityDetail = shallowRef<KnowledgeCityDetail | null>(null)
  const cityGraph = shallowRef<CityKnowledgeGraphData | null>(null)
  const loadingCities = ref(false)
  const loadingDetail = ref(false)
  const importing = ref(false)
  const searching = ref(false)
  const error = ref('')
  let cityRequest = 0
  let detailRequest = 0

  async function fetchCities() {
    const request = ++cityRequest
    loadingCities.value = true
    error.value = ''
    try {
      const items = await api.listKnowledgeCities()
      if (request === cityRequest) cities.value = items
    } catch (e) {
      if (request === cityRequest) error.value = errorMessage(e, '暂时无法连接知识库')
    } finally {
      if (request === cityRequest) loadingCities.value = false
    }
  }

  async function selectCity(city: string, filters?: KnowledgeFilters) {
    const request = ++detailRequest
    selectedCity.value = city
    cityDetail.value = null
    cityGraph.value = null
    error.value = ''
    loadingDetail.value = !!city
    if (!city) return
    const [detail, graph] = await Promise.allSettled([
      api.getKnowledgeCityDetail(city, filters ?? { limit: 1000 }), api.getKnowledgeCityGraph(city),
    ])
    if (request !== detailRequest) return
    if (detail.status === 'fulfilled') cityDetail.value = detail.value
    else error.value = errorMessage(detail.reason, '无法读取城市详情')
    if (graph.status === 'fulfilled') cityGraph.value = graph.value
    else error.value ||= errorMessage(graph.reason, '无法读取城市图谱')
    loadingDetail.value = false
  }

  async function refreshCity() {
    await fetchCities()
    if (error.value) return
    const city = cities.value.find(item => item.city === selectedCity.value) ?? cities.value[0]
    await selectCity(city?.city ?? '')
  }

  async function searchXhs(city: string, keywords: string) {
    searching.value = true
    try {
      return await api.searchXhsKnowledgeNotes({ city, keywords: keywords || '景点' })
    } finally { searching.value = false }
  }

  async function importAndRefresh(save: () => Promise<GuideImportResponse>) {
    importing.value = true
    error.value = ''
    try {
      const result = await save()
      if (!result.success) throw new Error('攻略导入失败')
      await Promise.all([fetchCities(), selectCity(result.city)])
      return result
    } catch (e) {
      error.value = errorMessage(e, '攻略导入失败，请检查后端连接')
      throw e
    } finally { importing.value = false }
  }

  function importGuide(payload: GuideImportRequest) {
    return importAndRefresh(() => api.importKnowledgeGuide(payload))
  }

  function ingestSelected(payload: XhsIngestRequest) {
    return importAndRefresh(() => api.ingestSelectedXhsNotes(payload))
  }

  async function removePoi(poiKey: string) {
    try {
      await api.deleteKnowledgePoi(poiKey)
      await refreshCity()
    } catch (e) {
      error.value = errorMessage(e, '删除失败，请稍后重试')
    }
  }

  return {
    cities, selectedCity, cityDetail, cityGraph, loadingCities, loadingDetail, importing, error,
    fetchCities, selectCity, refreshCity, importGuide, removePoi, searching, searchXhs, ingestSelected,
  }
})
