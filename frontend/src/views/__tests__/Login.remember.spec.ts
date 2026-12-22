import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ArcoVue from '@arco-design/web-vue'
import { useUserStore } from '@/stores/user'

// Arco 的响应式栅格在 jsdom 下需要 matchMedia
if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
}

const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))

const post = vi.fn()
vi.mock('@/api', () => ({ default: { post: (...args: unknown[]) => post(...args) } }))

import Login from '@/views/Login.vue'

const loginOk = {
  code: 0,
  message: 'ok',
  data: {
    access_token: 'a',
    refresh_token: 'r',
    user: { id: 1, username: 'tester', roles: [] },
    permissions: [],
  },
}

function mountLogin(): VueWrapper {
  return mount(Login, {
    global: { plugins: [ArcoVue] },
    attachTo: document.body,
  })
}

function textInputs(wrapper: VueWrapper) {
  return wrapper.findAll('input').filter((i) => i.attributes('type') !== 'checkbox')
}

function rememberCheckbox(wrapper: VueWrapper) {
  return wrapper.findAll('input').find((i) => i.attributes('type') === 'checkbox')!
}

async function fillAndSubmit(wrapper: VueWrapper, remember: boolean, username = 'tester') {
  const inputs = textInputs(wrapper)
  await inputs[0].setValue(username)
  await inputs[1].setValue('pw')
  await rememberCheckbox(wrapper).setValue(remember)
  post.mockResolvedValue(loginOk)
  await wrapper.find('form').trigger('submit')
  await flushPromises()
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  post.mockReset()
  push.mockReset()
  setActivePinia(createPinia())
})

describe('登录页记住我', () => {
  it('勾选后持久登录，重新打开自动填充用户名', async () => {
    const w1 = mountLogin()
    await fillAndSubmit(w1, true)
    expect(localStorage.getItem('remembered_username')).toBe('tester')
    expect(localStorage.getItem('access_token')).toBe('a')
    expect(sessionStorage.getItem('access_token')).toBeNull()
    w1.unmount()

    const w2 = mountLogin()
    await flushPromises()
    expect((textInputs(w2)[0].element as HTMLInputElement).value).toBe('tester')
    expect((rememberCheckbox(w2).element as HTMLInputElement).checked).toBe(true)
    w2.unmount()
  })

  it('不勾选登录态留在 sessionStorage，关闭浏览器即失效', async () => {
    const w = mountLogin()
    await fillAndSubmit(w, false)
    expect(localStorage.getItem('remembered_username')).toBeNull()
    expect(sessionStorage.getItem('access_token')).toBe('a')
    expect(localStorage.getItem('access_token')).toBeNull()
    w.unmount()

    // 模拟关闭浏览器：sessionStorage 清空后新会话不应被视为已登录
    sessionStorage.clear()
    setActivePinia(createPinia())
    const store = useUserStore()
    store.initFromStorage()
    expect(store.token).toBe('')
  })
})
