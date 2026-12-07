import { describe, it, expect, vi, afterEach } from 'vitest'
import { mount, enableAutoUnmount, type VueWrapper } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import InvoiceDetailDrawer from '@/views/billing/components/InvoiceDetailDrawer.vue'

// Arco 组件销毁后可能残留 requestAnimationFrame，触发 jsdom 未处理异常
enableAutoUnmount(afterEach)

// jsdom 不实现 window.matchMedia，Arco 响应式组件挂载时需要
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

const permissionState = vi.hoisted(() => ({ allowDiscountApply: true }))
vi.mock('@/stores/user', () => ({
  useUserStore: vi.fn(() => ({
    userInfo: { id: 7 },
    hasPermission: (p: string) =>
      p === 'billing:discount_apply' ? permissionState.allowDiscountApply : true,
  })),
}))

const baseInvoice = {
  id: 1,
  invoice_no: 'INV-TEST',
  status: 'pending_sales',
  final_amount: 900,
  customer_id: 1,
  customer_name: '测试客户',
  period_start: '2026-11-01',
  period_end: '2026-11-30',
  total_amount: 1000,
  discount_amount: 100,
  discount_reason: '大客户优惠',
  is_auto_generated: false,
  created_at: '2026-11-01T00:00:00',
  created_by_name: '系统',
  items: [] as Array<Record<string, unknown>>,
}

function mountDrawer(invoice: Record<string, unknown>) {
  return mount(InvoiceDetailDrawer, {
    props: { visible: true, invoice: invoice as never },
    global: {
      plugins: [ArcoVue],
      stubs: {
        'a-drawer': { template: '<div><slot /></div>' },
        'a-modal': { template: '<div><slot /></div>' },
      },
    },
  })
}

function removeButton(wrapper: VueWrapper) {
  return wrapper.findAll('button').find((b) => b.text() === '移除减免')
}

describe('结算单详情 - 移除减免', () => {
  it('有减免且处于可编辑窗口时渲染「移除减免」，点击 emit id', async () => {
    const w = mountDrawer(baseInvoice)
    const btn = removeButton(w)
    expect(btn).toBeDefined()
    await btn!.trigger('click')
    expect(w.emitted('remove-discount')?.[0]).toEqual([1])
  })

  it('无减免时不渲染「移除减免」', () => {
    expect(removeButton(mountDrawer({ ...baseInvoice, discount_amount: 0 }))).toBeUndefined()
  })

  it('客户确认后（pending_customer）不渲染「移除减免」', () => {
    const w = mountDrawer({ ...baseInvoice, status: 'pending_customer' })
    expect(removeButton(w)).toBeUndefined()
  })

  it('无 billing:discount_apply 权限时不渲染「移除减免」', () => {
    permissionState.allowDiscountApply = false
    try {
      expect(removeButton(mountDrawer(baseInvoice))).toBeUndefined()
    } finally {
      permissionState.allowDiscountApply = true
    }
  })
})

describe('结算单详情 - 客户确认节点回退', () => {
  it('pending_customer 渲染「回退」，点击 emit rollback id', async () => {
    const w = mountDrawer({ ...baseInvoice, status: 'pending_customer' })
    const btn = w.findAll('button').find((b) => b.text() === '回退')
    expect(btn).toBeDefined()
    await btn!.trigger('click')
    expect(w.emitted('rollback')?.[0]).toEqual([1])
  })

  it('pending_discount_approval（减免审批中）不渲染客户确认回退', () => {
    const w = mountDrawer({ ...baseInvoice, status: 'pending_discount_approval' })
    expect(w.findAll('button').some((b) => b.text() === '回退')).toBe(false)
  })
})
