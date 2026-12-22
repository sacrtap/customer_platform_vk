import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import GlobalSearch from '@/components/layout/GlobalSearch.vue'

const { pushMock, searchCustomersMock, canMock, navSectionsMock } = vi.hoisted(() => ({
  pushMock: vi.fn(),
  searchCustomersMock: vi.fn(),
  canMock: vi.fn(),
  navSectionsMock: [
    {
      key: 'core',
      title: '核心功能',
      items: [
        { kind: 'link', key: 'dashboard', label: '仪表盘', to: '/' },
        {
          kind: 'link',
          key: 'customers',
          label: '客户管理',
          to: '/customers',
          permission: 'customers:view',
        },
        {
          kind: 'group',
          key: 'billing',
          label: '结算管理',
          children: [
            { key: 'balance', label: '余额管理', to: '/billing/balances' },
            { key: 'invoices', label: '结算单管理', to: '/billing/invoices' },
          ],
        },
      ],
    },
  ],
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: pushMock }),
}))

vi.mock('@/api/customers', () => ({
  searchCustomers: searchCustomersMock,
}))

vi.mock('@/composables/useAppLayout', () => ({
  useAppLayout: () => ({
    navSections: { value: navSectionsMock },
    can: canMock,
  }),
}))

function mountSearch() {
  return mount(GlobalSearch, { attachTo: document.body })
}

describe('GlobalSearch', () => {
  beforeEach(() => {
    pushMock.mockReset()
    searchCustomersMock.mockReset()
    canMock.mockReset()
    canMock.mockReturnValue(true)
    document.body.innerHTML = ''
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('空关键词聚焦时展示可访问模块，且不请求客户接口', async () => {
    const wrapper = mountSearch()
    await wrapper.find('input').trigger('focus')

    const texts = wrapper.findAll('.panel-item').map((item) => item.text())
    expect(texts).toEqual(['仪表盘', '客户管理', '结算管理 / 余额管理', '结算管理 / 结算单管理'])
    expect(searchCustomersMock).not.toHaveBeenCalled()
  })

  it('搜索模块时包含父级菜单路径，点击跳转对应路由', async () => {
    const wrapper = mountSearch()
    await wrapper.find('input').setValue('余额')

    const item = wrapper.findAll('.panel-item').find((node) => node.text().includes('余额管理'))
    expect(item).toBeTruthy()
    expect(item!.text()).toContain('结算管理')
    expect(wrapper.find('mark').text()).toBe('余额')

    await item!.trigger('mousedown')
    expect(pushMock).toHaveBeenCalledWith('/billing/balances')
    expect(wrapper.find('.search-panel').exists()).toBe(false)
  })

  it('输入客户名称经防抖请求后点击进入客户详情', async () => {
    vi.useFakeTimers()
    searchCustomersMock.mockResolvedValue({
      data: { list: [{ id: 7, name: '测试客户', company_id: 1001 }] },
    })

    const wrapper = mountSearch()
    await wrapper.find('input').setValue('测试')
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()

    expect(searchCustomersMock).toHaveBeenCalledWith('测试', 8)
    const customerItem = wrapper
      .findAll('.panel-item')
      .find((node) => node.text().includes('测试客户'))
    expect(customerItem).toBeTruthy()

    await customerItem!.trigger('mousedown')
    expect(pushMock).toHaveBeenCalledWith('/customers/7')
    expect(wrapper.find('.search-panel').exists()).toBe(false)
  })

  it('无 customers:view 权限时不请求客户接口并展示权限提示', async () => {
    vi.useFakeTimers()
    canMock.mockImplementation((code: string) => code !== 'customers:view')

    const wrapper = mountSearch()
    await wrapper.find('input').setValue('测试')
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()

    expect(searchCustomersMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('无客户查看权限')
  })

  it('快速连续输入时丢弃过期请求结果', async () => {
    vi.useFakeTimers()
    let resolveFirst: (value: unknown) => void = () => {}
    searchCustomersMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFirst = resolve
        })
    )
    searchCustomersMock.mockResolvedValueOnce({
      data: { list: [{ id: 2, name: '新结果', company_id: 1002 }] },
    })

    const wrapper = mountSearch()
    await wrapper.find('input').setValue('旧')
    await vi.advanceTimersByTimeAsync(300)

    await wrapper.find('input').setValue('新')
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()

    resolveFirst({ data: { list: [{ id: 1, name: '旧结果', company_id: 1001 }] } })
    await flushPromises()

    expect(wrapper.text()).toContain('新结果')
    expect(wrapper.text()).not.toContain('旧结果')
  })

  it('无高亮项时 Enter 执行第一个结果', async () => {
    const wrapper = mountSearch()
    await wrapper.find('input').setValue('余额')
    await wrapper.find('input').trigger('keydown', { key: 'Enter' })

    expect(pushMock).toHaveBeenCalledWith('/billing/balances')
  })
})
