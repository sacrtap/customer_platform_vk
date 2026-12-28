import { ref, reactive, computed, onMounted } from 'vue'
import type { FormInstance } from '@arco-design/web-vue'
import { useRoute, useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { getCustomer, updateCustomer, getProfile, updateProfile } from '@/api/customers'
import { getCustomerBalance, getInvoices, getBalanceTrend } from '@/api/billing'
import type { Invoice, BalanceTrendItem } from '@/api/billing'
import { getDailyUsage } from '@/api/usage'
import type { DailyUsage } from '@/api/usage'
import { getCustomerHealthScore } from '@/api/analytics'
import type { CustomerHealthScore } from '@/api/analytics'
import type { Customer, CustomerProfile, Balance } from '@/types'
import { useCustomerStore } from '@/stores/customer'
import { useCustomerDict } from './useCustomerDict'
import { useCustomerTags } from './useCustomerTags'
import { useCustomerTabs } from './useCustomerTabs'

export interface EditForm {
  name: string
  company_id: number
  email: string
  account_type?: string
  industry_type_id: number | null
  price_policy?: string
  settlement_type?: string
  settlement_cycle?: string
  is_key_customer: boolean
  manager_id?: number
  erp_system?: string
  first_payment_date?: string
  onboarding_date?: string
  sales_manager_id?: number
  cooperation_status?: string
  is_settlement_enabled: boolean
  require_reconciliation: boolean
  is_disabled: boolean
  notes?: string
  is_real_estate: boolean | null
  scale_level?: string
  consume_level?: string
  /** 结算账户客户 ID（代扣余额），undefined=用自身余额 */
  settlement_account_id?: number | null
  /** 结算账户客户名称（回显用） */
  settlement_account_name?: string | null
}

export function useCustomerDetail() {
  const route = useRoute()
  const router = useRouter()
  const customerStore = useCustomerStore()

  const customerId = ref(Number(route.params.id))

  // ---- 客户基本信息 ----
  const customer = ref<Customer | null>(null)
  const loading = ref(false)

  // ---- 余额数据 ----
  const balance = ref<Balance | undefined>(undefined)
  const balanceLoading = ref(false)
  const balanceTrend = ref<BalanceTrendItem[]>([])
  const balanceTrendLoading = ref(false)

  // ---- 画像数据 ----
  const profile = ref<CustomerProfile | null>(null)
  const profileLoading = ref(false)

  // ---- 结算单 ----
  const invoices = ref<Invoice[]>([])
  const invoicesLoading = ref(false)
  const invoicesPagination = ref({ current: 1, pageSize: 20, total: 0 })

  // ---- 用量 ----
  const usageData = ref<DailyUsage[]>([])
  const usageLoading = ref(false)
  const usagePagination = ref({ current: 1, pageSize: 20, total: 0 })

  // ---- 健康分 ----
  const healthScore = ref<CustomerHealthScore | null>(null)
  const healthScoreLoading = ref(false)

  // ---- 编辑表单 ----
  const editModalVisible = ref(false)
  const editFormRef = ref<FormInstance>()
  const editLoading = ref(false)
  const editForm = reactive<EditForm>({
    name: '',
    company_id: 0,
    email: '',
    account_type: undefined,
    industry_type_id: null,
    price_policy: undefined,
    settlement_type: undefined,
    settlement_cycle: undefined,
    is_key_customer: false,
    manager_id: undefined,
    erp_system: undefined,
    first_payment_date: undefined,
    onboarding_date: undefined,
    sales_manager_id: undefined,
    cooperation_status: undefined,
    is_settlement_enabled: true,
    require_reconciliation: false,
    is_disabled: false,
    notes: undefined,
    is_real_estate: null,
    scale_level: undefined,
    consume_level: undefined,
    settlement_account_id: undefined,
    settlement_account_name: null,
  })

  const keyCustomerLoading = ref(false)

  const modalWidth = computed(() => {
    if (typeof window === 'undefined') return '1100px'
    const width = window.innerWidth
    if (width >= 1400) return '1100px'
    if (width >= 768) return '800px'
    return '100%'
  })

  const consumeLevelDisplay = computed(() => {
    if (!profile.value?.consume_level) return '-'
    const levelMap: Record<string, string> = { high: '高', medium: '中', low: '低' }
    return levelMap[profile.value.consume_level] || profile.value.consume_level
  })

  const profileExtensionList = computed(() => [
    { label: '月均拍摄量（实际）', value: profile.value?.monthly_avg_shots ?? '-' },
    { label: '月均拍摄量（预估）', value: profile.value?.monthly_avg_shots_estimated ?? '-' },
    { label: '预估年消费', value: profile.value?.estimated_annual_spend ?? '-' },
    { label: '2025年实际消费', value: profile.value?.actual_annual_spend_2025 ?? '-' },
  ])

  const pricePolicyOptions = [
    { label: '定价', value: 'pricing' },
    { label: '阶梯', value: 'tiered' },
    { label: '包年', value: 'yearly' },
  ]

  // ---- 子 composable: 字典数据 ----
  const dict = useCustomerDict()

  // ---- 子 composable: 标签管理 ----
  const tags = useCustomerTags(() => customerId.value)

  // ---- 子 composable: Tab 懒加载 ----
  const tabs = useCustomerTabs()

  // ---- 数据加载方法 ----
  const loadDetail = async () => {
    if (!customerId.value || isNaN(customerId.value) || customerId.value <= 0) {
      console.error('[loadDetail] Invalid customerId:', customerId.value)
      Message.error('无效的客户 ID，请检查路由参数')
      loading.value = false
      return
    }
    loading.value = true
    try {
      const [customerRes, profileRes, balanceRes, invoicesRes] = await Promise.all([
        getCustomer(customerId.value),
        getProfile(customerId.value).catch(() => null),
        getCustomerBalance(customerId.value).catch(() => null),
        getInvoices({
          customer_id: customerId.value,
          page: 1,
          page_size: invoicesPagination.value.pageSize,
        }).catch(() => null),
      ])
      customer.value = customerRes.data
      profile.value = profileRes?.data || null
      balance.value = balanceRes?.data
      const invoicesData = invoicesRes?.data
      invoices.value = invoicesData?.list || []
      invoicesPagination.value.current = 1
      invoicesPagination.value.total = invoicesData?.total ?? invoices.value.length
    } catch (error) {
      console.error('[loadDetail] API error:', error)
      Message.error('加载客户数据失败')
    } finally {
      loading.value = false
    }
  }

  const loadBalance = async () => {
    balanceLoading.value = true
    try {
      const [balanceRes, trendRes] = await Promise.all([
        getCustomerBalance(customerId.value),
        getBalanceTrend(customerId.value).catch(() => null),
      ])
      balance.value = balanceRes.data
      balanceTrend.value = trendRes?.data || []
      balanceTrendLoading.value = false
    } catch (error) {
      Message.error('加载余额数据失败')
      console.error('加载余额数据失败:', error)
    } finally {
      balanceLoading.value = false
    }
  }

  const loadProfile = async () => {
    profileLoading.value = true
    try {
      const [profileRes, healthRes] = await Promise.all([
        getProfile(customerId.value),
        getCustomerHealthScore(customerId.value).catch(() => null),
      ])
      profile.value = profileRes.data
      healthScore.value = healthRes?.data || null
      healthScoreLoading.value = false
    } catch (error) {
      Message.error('加载画像数据失败')
      console.error('加载画像数据失败:', error)
    } finally {
      profileLoading.value = false
    }
  }

  const loadInvoices = async (page?: number, pageSize?: number) => {
    invoicesLoading.value = true
    try {
      const currentPage = page || 1
      const size = pageSize || invoicesPagination.value.pageSize
      const res = await getInvoices({
        customer_id: customerId.value,
        page: currentPage,
        page_size: size,
      })
      invoices.value = res.data?.list || []
      invoicesPagination.value.current = currentPage
      invoicesPagination.value.pageSize = size
      invoicesPagination.value.total = res.data?.total ?? invoices.value.length
    } catch (error) {
      Message.error('加载结算单失败')
      console.error('加载结算单失败:', error)
    } finally {
      invoicesLoading.value = false
    }
  }

  const loadUsage = async (page?: number) => {
    usageLoading.value = true
    try {
      const currentPage = page || usagePagination.value.current
      const res = await getDailyUsage({
        customer_id: customerId.value,
        page: currentPage,
        page_size: usagePagination.value.pageSize,
      })
      usageData.value = res.data?.list || []
      usagePagination.value.total = res.data?.total || 0
    } catch (error: unknown) {
      usageData.value = []
      usagePagination.value.total = 0
      console.warn('[loadUsage] API error (showing empty state):', error)
    } finally {
      usageLoading.value = false
    }
  }

  // ---- Tab 切换处理（委托给 useCustomerTabs，再触发数据加载） ----
  const handleTabChange = (tabKey: string): void => {
    const loadType = tabs.handleTabChange(tabKey)
    if (loadType === 'profile') loadProfile()
    else if (loadType === 'balance') loadBalance()
    else if (loadType === 'invoices') loadInvoices()
    else if (loadType === 'usage') loadUsage()
  }

  // ---- 编辑表单操作 ----
  const openEdit = () => {
    if (profileLoading.value || !profile.value) {
      Message.warning('客户画像数据加载中，请稍后编辑')
      return
    }
    Object.assign(editForm, {
      name: customer.value?.name || '',
      company_id: Number(customer.value?.company_id) || 0,
      email: (customer.value?.email as string) ?? '',
      account_type: customer.value?.account_type || undefined,
      industry_type_id: (profile.value?.industry_type_id as number | null) ?? null,
      price_policy: customer.value?.price_policy
        ? { 定价: 'pricing', 阶梯: 'tiered', 包年: 'yearly' }[customer.value.price_policy] ||
          customer.value.price_policy
        : undefined,
      settlement_type: customer.value?.settlement_type || undefined,
      settlement_cycle: customer.value?.settlement_cycle || undefined,
      is_key_customer: customer.value?.is_key_customer || false,
      manager_id: customer.value?.manager_id || undefined,
      erp_system: customer.value?.erp_system || undefined,
      first_payment_date: customer.value?.first_payment_date || undefined,
      onboarding_date: customer.value?.onboarding_date || undefined,
      sales_manager_id: customer.value?.sales_manager_id || undefined,
      cooperation_status: customer.value?.cooperation_status || undefined,
      is_settlement_enabled: customer.value?.is_settlement_enabled ?? true,
      require_reconciliation: customer.value?.require_reconciliation ?? false,
      is_disabled: customer.value?.is_disabled ?? false,
      notes: customer.value?.notes || undefined,
      is_real_estate: (customer.value?.is_real_estate as boolean | null) ?? null,
      scale_level: profile.value?.scale_level || undefined,
      consume_level: profile.value?.consume_level || undefined,
      settlement_account_id: customer.value?.settlement_account_id ?? undefined,
      settlement_account_name: customer.value?.settlement_account_name ?? null,
    })
    editModalVisible.value = true
  }

  const closeEdit = () => {
    editModalVisible.value = false
    editFormRef.value?.resetFields()
  }

  const submitEdit = async (form: EditForm) => {
    editLoading.value = true
    try {
      await editFormRef.value?.validate()
      const editFormData = form
      const [basicRes, profileRes] = await Promise.all([
        updateCustomer(customerId.value, form),
        editFormData.scale_level || editFormData.consume_level
          ? updateProfile(customerId.value, {
              scale_level: editFormData.scale_level,
              consume_level: editFormData.consume_level,
              industry_type_id: editFormData.industry_type_id,
            })
          : Promise.resolve(null),
      ])
      customer.value = basicRes.data
      if (profileRes?.data) profile.value = profileRes.data
      if (basicRes.data) {
        customerStore.updateCachedCustomerPart(
          customerId.value,
          'customer',
          basicRes.data as Customer
        )
      }
      closeEdit()
      Message.success('客户信息已更新')
      return true
    } catch (error: unknown) {
      const err = error as Error
      if (err.message && err.message !== 'Error') {
        Message.error(err.message)
      } else {
        Message.error('更新失败，请查看浏览器控制台获取详细信息')
      }
      console.error('更新失败:', error)
      return false
    } finally {
      editLoading.value = false
    }
  }

  const toggleKeyCustomer = async () => {
    keyCustomerLoading.value = true
    try {
      const wasKeyCustomer = customer.value?.is_key_customer
      await updateCustomer(customerId.value, {
        is_key_customer: !wasKeyCustomer,
      })
      Message.success(wasKeyCustomer ? '已取消重点客户' : '已设为重点客户')
      if (customer.value) {
        customer.value.is_key_customer = !wasKeyCustomer
        customerStore.updateCachedCustomerPart(customerId.value, 'customer', customer.value)
      }
    } catch (error) {
      Message.error('操作失败')
      console.error('切换重点客户失败:', error)
    } finally {
      keyCustomerLoading.value = false
    }
  }

  const viewInvoice = (record: Invoice) => {
    Message.info(`查看结算单：${record.invoice_no}`)
  }

  const goBack = () => {
    router.back()
  }

  onMounted(() => {
    loadDetail()
    dict.loadAllDictData()
  })

  return {
    // 基本信息
    customer,
    loading,
    customerId,
    goBack,

    // Tab 管理
    activeTab: tabs.activeTab,
    handleTabChange,
    shouldRenderBalanceTrend: tabs.shouldRenderBalanceTrend,

    // 余额
    balance,
    balanceLoading,
    balanceTrend,
    balanceTrendLoading,
    loadBalance,

    // 画像
    profile,
    profileLoading,
    healthScore,
    healthScoreLoading,
    consumeLevelDisplay,
    profileExtensionList,
    loadProfile,

    // 结算单
    invoices,
    invoicesLoading,
    invoicesPagination,
    loadInvoices,

    // 用量
    usageData,
    usageLoading,
    usagePagination,
    loadUsage,

    // 编辑表单
    editModalVisible,
    editForm,
    editFormRef,
    editLoading,
    modalWidth,
    pricePolicyOptions,
    openEdit,
    closeEdit,
    submitEdit,

    // 重点客户
    keyCustomerLoading,
    toggleKeyCustomer,

    // 结算单操作
    viewInvoice,

    // 字典数据
    managers: dict.managers,
    industryTypes: dict.industryTypes,
    industryTypesLoading: dict.industryTypesLoading,
    cooperationStatuses: dict.cooperationStatuses,
    erpSystems: dict.erpSystems,

    // 标签管理
    tagSelectorVisible: tags.tagSelectorVisible,
    tagSelectorLoading: tags.tagSelectorLoading,
    customerTags: tags.customerTags,
    allTags: tags.allTags,
    allTagsLoading: tags.allTagsLoading,
    openTagSelector: tags.openTagSelector,
    closeTagSelector: tags.closeTagSelector,
    addTags: tags.addTags,
    removeTag: tags.removeTag,

    // 刷新
    loadDetail,
  }
}
