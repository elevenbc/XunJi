import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import SettingsModal from '@/components/settings/SettingsModal.vue'
import * as api from '@/services/api'
import { renderer, TestElement } from './workbenchRenderer'

const base = 'http://localhost:8000'
const masked = 'a1=d••••••••ew=='
const waiting = { session_id: 'session', status: 'waiting_login', message: '请扫码登录' } as const
let unmount: (() => void) | undefined

async function mountModal() {
  vi.useFakeTimers()
  vi.stubGlobal('document', { activeElement: null })
  vi.spyOn(api, 'getRuntimeApiBaseUrl').mockReturnValue(base)
  vi.spyOn(api, 'getRuntimeSettings').mockResolvedValue({
    api_base_url: base, xhs_cookie: 'old', openai_api_key: '', openai_base_url: '', openai_model: '',
    vite_amap_web_key: '', vite_amap_web_js_key: '', google_maps_api_key: '', google_maps_proxy: '',
  })
  vi.spyOn(api, 'listUserMemory').mockResolvedValue([])
  const start = vi.spyOn(api, 'startXhsLogin').mockResolvedValue(waiting)
  const poll = vi.spyOn(api, 'getXhsLoginStatus').mockResolvedValue(waiting)
  const cancel = vi.spyOn(api, 'cancelXhsLogin').mockResolvedValue({
    ...waiting, status: 'cancelled', message: '已取消登录',
  })
  const importCookie = vi.spyOn(api, 'importXhsCookie').mockResolvedValue({
    success: true, valid: true, message: 'Cookie 有效', data: { xhs_cookie: masked },
  })
  const root = new TestElement('root')
  const saved = vi.fn()
  const app = renderer.createApp(SettingsModal, { onSaved: saved })
  app.mount(root)
  unmount = () => app.unmount()
  await vi.advanceTimersByTimeAsync(0)
  const field = root.find('label', el => el.content.trim() === 'Cookie').find('input', () => true)
  return { root, field, saved, start, poll, cancel, importCookie }
}

afterEach(() => {
  unmount?.()
  unmount = undefined
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('小红书 Cookie 更新', () => {
  it('搜索验证失败时保留扫码窗口，重新验证同一会话后才更新配置', async () => {
    const { root, field, saved, start, poll } = await mountModal()
    poll.mockResolvedValueOnce({ ...waiting, message: '攻略搜索验证失败', can_retry: true })
    const retry = vi.spyOn(api, 'retryXhsLogin').mockResolvedValue({
      ...waiting, status: 'completed', settings: { xhs_cookie: masked },
    })
    await root.button('扫码切换账号').click()
    await vi.advanceTimersByTimeAsync(1500)
    expect(root.content).toContain('攻略搜索验证失败')
    expect(field.value).toBe('old')
    await root.button('重新验证').click()
    expect(retry).toHaveBeenCalledWith('session', base)
    expect(start).toHaveBeenCalledOnce()
    expect(saved).toHaveBeenCalledOnce()
    expect(field.value).toBe(masked)
  })

  it('扫码切换账号使用独立登录窗口，取消后保留原设置', async () => {
    const { root, field, saved, start, cancel } = await mountModal()
    await root.button('扫码切换账号').click()
    expect(start).toHaveBeenCalledWith(base, true)
    await root.button('取消登录').click()
    expect(cancel).toHaveBeenCalledWith(base)
    expect(field.value).toBe('old')
    expect(saved).not.toHaveBeenCalled()
  })

  it('扫码完成后只更新脱敏 Cookie，通知页面并停止轮询', async () => {
    const { root, field, saved, start, poll } = await mountModal()
    poll.mockResolvedValueOnce(waiting).mockResolvedValueOnce({
      ...waiting, status: 'completed', valid: true, message: '自动更新成功', settings: { xhs_cookie: masked },
    })
    await root.button('一键扫码更新').click()
    expect(start).toHaveBeenCalledWith(base)
    expect(root.content).toContain('请扫码登录')
    await vi.advanceTimersByTimeAsync(1500)
    expect(poll).toHaveBeenCalledWith(base)
    expect(saved).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1500)
    expect(field.value).toBe(masked)
    expect(root.content).toContain('自动更新成功')
    expect(root.button('检测 Cookie').props.disabled).toBe(false)
    expect(saved).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(3000)
    expect(poll).toHaveBeenCalledTimes(2)
  })

  it('取消登录后不再轮询或覆盖原 Cookie', async () => {
    const { root, field, saved, poll, cancel } = await mountModal()
    await root.button('一键扫码更新').click()
    await root.button('取消登录').click()
    await vi.advanceTimersByTimeAsync(3000)
    expect(cancel).toHaveBeenCalledWith(base)
    expect(root.content).toContain('已取消登录')
    expect(field.value).toBe('old')
    expect(poll).not.toHaveBeenCalled()
    expect(saved).not.toHaveBeenCalled()
  })

  it('关闭设置后停止轮询并取消未完成的登录', async () => {
    const { root, poll, cancel } = await mountModal()
    await root.button('一键扫码更新').click()
    await root.button('关闭').click()
    await vi.advanceTimersByTimeAsync(3000)
    expect(poll).not.toHaveBeenCalled()
    expect(cancel).toHaveBeenCalledOnce()
  })

  it('读取剪贴板并导入后显示验证结果', async () => {
    const { root, field, saved, importCookie } = await mountModal()
    const raw = "curl -b 'a1=device; web_session=new=='"
    const readText = vi.fn().mockResolvedValue(raw)
    vi.stubGlobal('navigator', { clipboard: { readText } })
    await root.button('剪贴板智能导入').click()
    expect(readText).toHaveBeenCalledOnce()
    expect(importCookie).toHaveBeenCalledWith(raw, base)
    expect(field.value).toBe(masked)
    expect(root.content).toContain('Cookie 有效')
    expect(saved).toHaveBeenCalledOnce()
  })

  it('剪贴板未授权时允许手动粘贴并在导入后移除原文', async () => {
    const { root, saved, importCookie } = await mountModal()
    vi.stubGlobal('navigator', { clipboard: { readText: vi.fn().mockRejectedValue(new Error('denied')) } })
    await root.button('剪贴板智能导入').click()
    expect(importCookie).not.toHaveBeenCalled()
    const input = root.find('textarea', () => true)
    input.value = 'Cookie: a1=device; web_session=new=='
    input.dispatchEvent(new Event('input'))
    await nextTick()
    await root.button('识别并更新').click()
    expect(importCookie).toHaveBeenCalledWith(input.value, base)
    expect(saved).toHaveBeenCalledOnce()
    expect(() => root.find('textarea', () => true)).toThrow()
  })
})
