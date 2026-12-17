import { describe, it, expect, vi, afterEach } from 'vitest'
import { mount, enableAutoUnmount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import { nextTick } from 'vue'
import AddCustomerModal from '@/views/customers/components/AddCustomerModal.vue'

// 避免 jsdom 卸载后残留 rAF
enableAutoUnmount(afterEach)

// jsdom 缺少 window.matchMedia，Arco a-modal 的响应式监听会调用它
if (!window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList
}

vi.mock('@/api/customers', () => ({
  createCustomer: vi.fn().mockResolvedValue({ data: {} }),
}))

vi.mock('@/components/CustomerAutoComplete.vue', () => ({
  default: { name: 'CustomerAutoComplete', template: '<div />' },
}))

const baseProps = {
  visible: false,
  managers: [],
  cooperationStatuses: [],
  erpSystems: [],
}

async function mountModal(industryTypes: Array<{ id: number; name: string; sort_order: number }>) {
  const wrapper = mount(AddCustomerModal, {
    global: { plugins: [ArcoVue] },
    props: { ...baseProps, industryTypes },
  })
  await nextTick()
  return wrapper
}

interface CreateFormVM {
  form: { industry_type_id: number | undefined }
}

describe('AddCustomerModal — 行业类型默认值', () => {
  it('字典已加载时，打开弹框默认选中“房产经纪”', async () => {
    const wrapper = await mountModal([
      { id: 1, name: '项目', sort_order: 1 },
      { id: 2, name: '房产经纪', sort_order: 2 },
    ])
    await wrapper.setProps({ visible: true })
    await nextTick()

    expect((wrapper.vm as unknown as CreateFormVM).form.industry_type_id).toBe(2)
  })

  it('弹框打开早于字典加载时，字典到达后回填“房产经纪”', async () => {
    const wrapper = await mountModal([])
    await wrapper.setProps({ visible: true })
    await nextTick()
    expect((wrapper.vm as unknown as CreateFormVM).form.industry_type_id).toBeUndefined()

    await wrapper.setProps({
      industryTypes: [
        { id: 1, name: '项目', sort_order: 1 },
        { id: 2, name: '房产经纪', sort_order: 2 },
      ],
    })
    await nextTick()
    expect((wrapper.vm as unknown as CreateFormVM).form.industry_type_id).toBe(2)
  })

  it('字典中没有“房产经纪”时保持未选择', async () => {
    const wrapper = await mountModal([{ id: 1, name: '项目', sort_order: 1 }])
    await wrapper.setProps({ visible: true })
    await nextTick()

    expect((wrapper.vm as unknown as CreateFormVM).form.industry_type_id).toBeUndefined()
  })

  it('用户清空行业后字典刷新不覆盖用户输入', async () => {
    const wrapper = await mountModal([{ id: 2, name: '房产经纪', sort_order: 2 }])
    await wrapper.setProps({ visible: true })
    await nextTick()
    ;(wrapper.vm as unknown as CreateFormVM).form.industry_type_id = undefined
    await wrapper.setProps({
      industryTypes: [
        { id: 2, name: '房产经纪', sort_order: 2 },
        { id: 3, name: '房产平台', sort_order: 3 },
      ],
    })
    await nextTick()

    expect((wrapper.vm as unknown as CreateFormVM).form.industry_type_id).toBeUndefined()
  })
})
