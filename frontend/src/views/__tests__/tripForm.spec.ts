import { afterEach, expect, it, vi } from 'vitest'
import TripForm from '@/components/planner/TripForm.vue'
import { renderer, TestElement } from './workbenchRenderer'

afterEach(() => vi.unstubAllGlobals())

it('sends optional access choices and an explicit first arrival without mixing scopes', async () => {
  vi.stubGlobal('document', { activeElement: null })
  const generate = vi.fn()
  const root = new TestElement('root')
  const app = renderer.createApp(TripForm, { onGenerate: generate })
  app.mount(root)
  const submit = () => (root.find('form', () => true).props.onSubmit as (e: Event) => void)(new Event('submit'))
  try {
    await root.button('北京').click()
    await root.button('北京南站').click()
    const time = root.find('input', el => el.props.type === 'time')
    ;(time.props['onUpdate:modelValue'] as (value: string) => void)('08:40')
    submit()
    expect(generate.mock.calls[0][0]).toMatchObject({
      access: { mode: 'full', origin: '北京南站', destination: '' },
      flexible_start: false, first_arrival: '08:40',
    })
    const scope = root.find('input', el => el.props.value === 'visits')
    ;(scope.props['onUpdate:modelValue'] as (value: string) => void)('visits')
    submit()
    expect(generate.mock.calls[1][0].access).toEqual({ mode: 'visits' })
  } finally {
    app.unmount()
  }
})

it('keeps independent city and regional stays and submits the regional 30-day limit', async () => {
  vi.stubGlobal('document', { activeElement: null })
  const generate = vi.fn()
  const root = new TestElement('root')
  const app = renderer.createApp(TripForm, { onGenerate: generate })
  app.mount(root)
  const increase = () => root.find('button', el => el.props['aria-label'] === '增加第1站天数')
  const submit = () => (root.find('form', () => true).props.onSubmit as (e: Event) => void)(new Event('submit'))
  try {
    await root.button('北京').click()
    submit()
    expect(generate.mock.calls[0][0]).not.toHaveProperty('compare_routes')
    const checkbox = root.find('input', el => el.props.type === 'checkbox')
    ;(checkbox.props['onUpdate:modelValue'] as (value: boolean) => void)(true)
    submit()
    expect(generate.mock.calls[1][0]).toHaveProperty('compare_routes', true)
    await root.button('省域环线').click()
    await root.button('新疆').click()
    expect(root.content).toContain('省域模式只需填总天数')
    for (let days = 3; days < 30; days++) await increase().click()
    expect(increase().props.disabled).toBe(true)
    submit()
    expect(generate).toHaveBeenLastCalledWith(expect.objectContaining({
      scope: 'province', route_mode: 'regional_loop', travel_days: 30, cities: [{ city: '新疆', days: 30 }],
    }))
    await root.button('单城市').click()
    for (let days = 3; days < 15; days++) await increase().click()
    expect(increase().props.disabled).toBe(true)
    submit()
    expect(generate).toHaveBeenLastCalledWith(expect.objectContaining({
      scope: 'auto', route_mode: 'auto', city: '北京', travel_days: 15,
    }))
    await root.button('多城市').click()
    await root.button('西安').click()
    submit()
    expect(generate).toHaveBeenLastCalledWith(expect.objectContaining({
      route_mode: 'strict_stays', cities: [{ city: '北京', days: 15 }, { city: '西安', days: 2 }],
    }))
  } finally {
    app.unmount()
  }
})
