import api from './index'
import type { ApiResponse, IndustryType, PricePolicy } from '@/types'

export interface CustomerCreate {
  company_id: number
  name: string
  email?: string
  account_type?: string
  industry_type_id?: number
  settlement_type?: string
  is_real_estate?: boolean
  settlement_cycle?: string
  is_key_customer?: boolean
  require_reconciliation?: boolean
  manager_id?: number
  sales_manager_id?: number
}

// 获取客户列表
export function getCustomers(params?: {
  page?: number
  page_size?: number
  keyword?: string
  account_type?: string
  industry?: string
  scale_level?: string
  consume_level?: string
  manager_id?: number
  sales_manager_id?: number
  settlement_type?: string
  is_key_customer?: boolean | string
  is_real_estate?: boolean | string
  is_settlement_enabled?: boolean | string
  is_disabled?: boolean | string
  require_reconciliation?: boolean | string
  incomplete_profile?: string
  mine?: string
  sort_by?: string
  sort_order?: 'asc' | 'desc'
  force_refresh?: boolean
}) {
  return api.get('/customers', { params })
}

// 获取客户详情
export function getCustomer(id: number) {
  return api.get(`/customers/${id}`)
}

// 创建客户
export function createCustomer(data: {
  company_id: number
  name: string
  account_type?: string
  industry_type_id?: number
  industry?: string
  price_policy?: PricePolicy | string
  manager_id?: number | null
  sales_manager_id?: number | null
  settlement_cycle?: string
  settlement_type?: string
  is_key_customer?: boolean
  require_reconciliation?: boolean
  is_real_estate?: boolean | null
  email?: string
  /** 结算账户客户 ID（代扣余额），null=用自身余额 */
  settlement_account_id?: number | null
}) {
  return api.post('/customers', data)
}

// 更新客户
export function updateCustomer(
  id: number,
  data: {
    company_id?: number // 公司 ID 可编辑
    name?: string
    account_type?: string
    industry_type_id?: number | null
    price_policy?: PricePolicy | string
    manager_id?: number | null
    settlement_cycle?: string
    settlement_type?: string
    is_key_customer?: boolean
    is_real_estate?: boolean | null
    email?: string
    erp_system?: string
    first_payment_date?: string
    onboarding_date?: string
    sales_manager_id?: number | null
    cooperation_status?: string
    is_settlement_enabled?: boolean
    require_reconciliation?: boolean
    is_disabled?: boolean
    notes?: string
    /** 结算账户客户 ID（代扣余额），null=用自身余额，不能为自身 */
    settlement_account_id?: number | null
  }
) {
  return api.put(`/customers/${id}`, data)
}

// 删除客户
export function deleteCustomer(id: number) {
  return api.delete(`/customers/${id}`)
}

// 获取客户画像
export function getProfile(customerId: number) {
  return api.get(`/customers/${customerId}/profile`)
}

// 更新客户画像
export function updateProfile(
  customerId: number,
  data: {
    scale_level?: string
    consume_level?: string
    industry_type_id?: number | null
    is_real_estate?: boolean
    description?: string
    monthly_avg_shots?: number
    monthly_avg_shots_estimated?: number
    estimated_annual_spend?: number
    actual_annual_spend_2025?: number
  }
) {
  return api.put(`/customers/${customerId}/profile`, data)
}

// Excel 导入
export function importCustomers(file: File, dryRun = false) {
  const formData = new FormData()
  formData.append('file', file)
  return api.post(`/customers/import${dryRun ? '?dry_run=true' : ''}`, formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  })
}

// 下载导入模板
export function downloadImportTemplate() {
  return api.get('/customers/import-template', {
    responseType: 'blob',
  })
}

// Excel 导出
export function exportCustomers(params?: {
  keyword?: string
  account_type?: string
  industry?: string
  scale_level?: string
  consume_level?: string
  manager_id?: number
  sales_manager_id?: number
  settlement_type?: string
  is_key_customer?: boolean
  is_real_estate?: boolean
  require_reconciliation?: boolean
  incomplete_profile?: string
  mine?: string
}) {
  return api.get('/customers/export', {
    params,
    responseType: 'blob',
  })
}

// 批量更新客户
export function batchUpdateCustomers(customerIds: number[], fields: Record<string, unknown>) {
  return api.post('/customers/batch-update', { customer_ids: customerIds, fields })
}

// KPI 聚合统计
export function getKpiStats(params?: {
  account_type?: string
  industry?: string
  mine?: string
  force_refresh?: boolean
}) {
  return api.get('/customers/kpi-stats', { params })
}

// 获取行业类型字典
export function getIndustryTypes() {
  return api.get<IndustryType[]>('/dicts/industry_types')
}

// ─── 全局搜索 ───────────────────────────────────────────────────

export interface CustomerSearchItem {
  id: number
  name: string
  company_id: number
}

/** 全局搜索客户（轻量：仅 id/name/company_id，不做列表重聚合） */
export function searchCustomers(keyword: string, limit = 8) {
  return api.get('/customers/search', {
    params: { keyword, limit },
  }) as unknown as Promise<ApiResponse<{ list: CustomerSearchItem[] }>>
}
