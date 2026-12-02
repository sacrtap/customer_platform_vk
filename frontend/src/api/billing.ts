import api from './index'
import type { Tier } from '@/utils/tiers'
import {
  fetchExport,
  fetchImportTemplate,
  importFile,
  LONG_RUNNING_REQUEST_TIMEOUT,
} from './_excel'

// 导入/导出请求助手统一下沉至 api/_excel.ts（管理页共用），此处 re-export 保持既有调用方不变
export { fetchExport, fetchImportTemplate, importFile }

// ==================== 余额管理 ====================

export interface Balance {
  id: number
  customer_id: number
  company_id?: number
  customer_name?: string
  account_type?: string
  industry_type?: string
  settlement_type?: string
  is_key_customer?: boolean
  total_amount: number
  real_amount: number
  bonus_amount: number
  used_total: number
  used_real: number
  used_bonus: number
  last_recharge_at?: string
  /** 近 30 天日均消耗（无消费记录时 null） */
  daily_avg_cost: number | null
  /** 近 30 天有消费的天数 */
  consumption_days: number
  /** 预计剩余天数（null = 无消耗或后付费）；包年客户为套餐到期剩余天数 */
  days_remaining: number | null
  /** 客户级计费策略：pricing/tiered/yearly */
  price_policy?: string | null
  /** 是否为包年客户（有包年规则记录，含已过期） */
  is_package?: boolean
  /** 套餐剩余额度（元）；包年已过期时为 0 */
  package_remaining_amount?: number | null
  /** 套餐内累计消耗（元，实时含未结算）；包年客户「已消耗」列取此值，非包年/已过期为 null */
  package_consumed_amount?: number | null
  /** 套餐剩余次数（限量套餐）；不限量套餐为 null */
  package_remaining_count?: number | null
  /** 套餐基础年费（元） */
  package_base_fee?: number | null
  /** 套餐总次数上限（限量套餐） */
  package_limit_count?: number | null
  /** 是否不限量套餐 */
  package_is_unlimited?: boolean | null
  /** 套餐是否已过期 */
  package_expired?: boolean
  /** 套餐到期日期（CST 日期串） */
  package_expiry_date?: string | null
}

export interface BalanceStats {
  /** 预付费客户（含未设置结算类型）余额合计 */
  total_balance_prepaid: number
  /** 预付费客户数（含未设置结算类型） */
  prepaid_customers: number
  /** 后付费客户余额合计（负值 = 已消耗未回款） */
  total_balance_postpaid: number
  /** 后付费客户数 */
  postpaid_customers: number
  /** 应收款（净）= 后付费客户欠款合计 */
  postpaid_receivable: number
  this_month_count: number
  this_month_amount: number
  this_month_real_amount: number
  this_month_bonus_amount: number
  /** 余额 < 1 万的预付费客户数 */
  low_balance_count: number
  /** days_remaining ≤ 7 的预付费客户数 */
  burning_soon_count: number
}

export interface BalanceQueryParams {
  customer_id?: number
  keyword?: string
  account_type?: string
  industry?: string
  manager_id?: number
  sales_manager_id?: number
  recharge_date_from?: string
  recharge_date_to?: string
  tag_ids?: string
  is_key_customer?: string
  is_real_estate?: string
  is_settlement_enabled?: string
  is_disabled?: string
  settlement_type?: string
  erp_system?: string
  cooperation_status?: string
  /** 结算类型分组：prepaid = 非后付费（含未设置），postpaid = 后付费 */
  settlement_group?: 'prepaid' | 'postpaid'
  balance_min?: number
  balance_max?: number
}

export function getBalances(
  params?: BalanceQueryParams & {
    sort_by?: string
    sort_order?: string
    page?: number
    page_size?: number
  }
) {
  return api.get('/billing/balances', { params })
}

export function getBalanceStats(params?: {
  keyword?: string
  industry?: string
  account_type?: string
  manager_id?: number
  sales_manager_id?: number
  is_key_customer?: boolean
  is_real_estate?: boolean
  is_settlement_enabled?: boolean
  is_disabled?: boolean
  settlement_type?: string
  erp_system?: string
  cooperation_status?: string
  tag_ids?: string
}) {
  return api.get<BalanceStats>('/billing/balance-stats', { params })
}

export function getCustomerBalance(customerId: number) {
  return api.get(`/billing/customers/${customerId}/balance`)
}

export interface RechargeParams {
  customer_id: number
  real_amount: number
  bonus_amount?: number
  payment_proof?: string
  remark?: string
}

export function recharge(data: RechargeParams) {
  return api.post('/billing/recharge', data)
}

export function recalculateBalance(customerId: number) {
  return api.post(`/billing/customers/${customerId}/balance/recalculate`)
}

export interface RechargeRecord {
  id: number
  customer_id: number
  real_amount: number
  bonus_amount: number
  total_amount: number
  operator_id: number
  payment_proof?: string
  remark?: string
  /** 业务归期（实际回款日 / 手动充值当天），YYYY-MM-DD */
  recharge_date?: string | null
  /** CRM 来源回款（本地镜像 ID），手动/Excel 充值为 null */
  crm_payment_id?: number | null
  /** CRM 回款外部 ID，仅展示用 */
  crm_payment_external_id?: number | null
  /** 入账操作时刻（与业务归期分开） */
  created_at: string
}

export function getRechargeRecords(params?: {
  customer_id?: number
  page?: number
  page_size?: number
}) {
  return api.get('/billing/recharge-records', { params })
}

export interface RevokeRechargePayload {
  /** 撤销原因（必填，≤500 字） */
  reason: string
  /** 余额不足以回退时由超级管理员确认强制撤销（线下核对欠款） */
  force?: boolean
}

export interface RevokeRechargeResult {
  recharge_record_id: number
  customer_id: number
  real_amount: string
  bonus_amount: string
  recharge_date: string | null
  needs_manual_reconciliation: boolean
  shortfall_real: string
  shortfall_bonus: string
  balance: { real_amount: string; bonus_amount: string; total_amount: string }
}

/** 撤销一笔手动/Excel 充值：软删记录并回退余额（CRM 来源须走 CRM 回款页撤销） */
export function revokeRechargeRecord(recordId: number, payload: RevokeRechargePayload) {
  return api.post(`/billing/recharge-records/${recordId}/revoke`, payload)
}

// ==================== 消费记录 ====================

export interface ConsumptionRecord {
  id: number
  customer_id: number
  invoice_id?: number
  invoice_no?: string | null
  /** 关联 VR 结算单（与 invoice 二选一）：VR 扣款的记录仅此组字段有值 */
  vr_settlement_id?: number | null
  vr_settlement_no?: string | null
  /** 实际扣款客户（代扣场景为结算账户客户，与入口客户可能不同） */
  actual_customer_name?: string | null
  actual_company_id?: number | null
  amount: number
  bonus_used: number
  real_used: number
  balance_after: number
  consumed_at: string
}

export function getConsumptionRecords(params?: {
  customer_id?: number
  page?: number
  page_size?: number
}) {
  return api.get('/billing/consumption-records', { params })
}

// ==================== 定价规则 ====================

export interface PricingRule {
  id: number
  customer_id?: number
  /** 客户编号（对外可读主键），与余额列表口径一致；列表接口自 2026-10-30 起返回 */
  company_id?: number
  customer_name?: string
  device_type?: string
  layer_type?: string
  pricing_type: 'fixed' | 'tiered' | 'package'
  unit_price?: number
  multi_floor_pricing_type?: 'unified' | 'incremental'
  additional_floor_price?: number
  tiers?: Tier[] | null
  package_type?: string
  package_limits?: Record<string, unknown>
  effective_date?: string
  expiry_date?: string | null
}

export function getPricingRules(params?: {
  customer_id?: number
  keyword?: string
  device_type?: string
  layer_type?: string
  pricing_type?: string
  page?: number
  page_size?: number
}) {
  return api.get('/billing/pricing-rules', { params })
}

export function createPricingRule(data: Partial<PricingRule>) {
  return api.post('/billing/pricing-rules', data)
}

export function updatePricingRule(id: number, data: Partial<PricingRule>) {
  return api.put(`/billing/pricing-rules/${id}`, data)
}

export function deletePricingRule(id: number) {
  return api.delete(`/billing/pricing-rules/${id}`)
}

// ==================== 定价规则冲突检查 ====================

export interface ConflictCheckParams {
  customer_id: number
  pricing_type: 'fixed' | 'tiered' | 'package'
  device_type?: string
  layer_type?: string
  effective_date: string
  expiry_date?: string
  exclude_id?: number
}

export interface ConflictRule {
  id: number
  pricing_type: string
  effective_date: string | null
  expiry_date: string | null
}

export interface ConflictCheckResult {
  has_conflict: boolean
  conflicting_rules: ConflictRule[]
}

export function checkPricingRuleConflict(params: ConflictCheckParams) {
  return api.get<ConflictCheckResult>('/billing/pricing-rules/check-conflict', { params })
}

// ==================== 结算单管理 ====================

/** 当前节点待审批人（结算单 / VR 结算单共用，后端实时解析，无快照） */
export interface PendingApprover {
  /** 当前节点状态值 */
  node: string
  /** 节点中文名（如：运营经理确认 / 销售经理确认 / 减免审批 / 客户确认） */
  label: string
  /** customer_ops=客户运营；customer_sales=客户销售；permission_role=角色权限；none=无待办 */
  assignee_type: 'customer_ops' | 'customer_sales' | 'permission_role' | 'none'
  user_id?: number | null
  user_name?: string | null
  /** 客户负责人节点才有值：该负责人是否具备本节点权限 */
  has_permission?: boolean | null
  /** 节点可能卡住的原因（未指定负责人/缺权限），无问题时为 null */
  warning?: string | null
}

export interface InvoiceItem {
  id?: number | null
  /** 包年明细无设备/楼层概念，后端返回 null（DB 列可空） */
  device_type?: string | null
  layer_type?: string | null
  quantity: number
  unit_price: number
  subtotal?: number | null
  additional_floor_price?: number | null
  multi_floor_pricing_type?: 'unified' | 'incremental' | null
  order_count?: number | null
  pricing_rule_id?: number | null
  pricing_type?: 'fixed' | 'tiered' | 'package' | null
  package_type?: 'unlimited' | 'limited' | null
  base_fee?: number | null
  limit_count?: number | null
  over_limit_quantity?: number | null
  over_limit_unit_price?: number | null
  over_limit_cost?: number | null
  usage_cost?: number | null
  period_days?: number | null
  tiers?: unknown
}

export interface Invoice {
  id: number
  invoice_no: string
  customer_id: number
  customer_name?: string
  /** 客户指定的运营经理 ID（用于前端判断确认按钮是否可点击） */
  customer_manager_id?: number | null
  /** 客户指定的销售经理 ID（用于前端判断确认按钮是否可点击） */
  customer_sales_manager_id?: number | null
  /** 客户指定的销售经理姓名（列表「销售经理」列展示） */
  customer_sales_manager_name?: string | null
  /** 客户「是否对账」；否/空 → 提交跳过运营与销售确认 */
  customer_require_reconciliation?: boolean | null
  /** 当前节点待审批人（后端实时按客户当前运营/销售/角色权限解析） */
  pending_approver?: PendingApprover | null
  period_start: string
  period_end: string
  total_amount: number
  discount_amount?: number
  discount_reason?: string
  discount_attachment?: string
  final_amount: number
  /** 本次客户确认将从余额扣减的金额（包年段不扣余额；0 表示确认即完成） */
  deductible_amount?: number
  /** 不扣余额的包年段金额（详情接口返回） */
  package_excluded_amount?: number
  status:
    | 'draft'
    | 'pending_ops'
    | 'pending_sales'
    | 'pending_discount_approval'
    | 'pending_customer'
    | 'customer_confirmed'
    | 'completed'
    | 'cancelled'
  is_auto_generated: boolean
  items?: InvoiceItem[]
  approver_id?: number
  approver_name?: string | null
  approved_at?: string
  discount_applied_at?: string
  discount_approver_id?: number | null
  discount_approver_name?: string | null
  discount_approved_at?: string | null
  discount_approval_comment?: string | null
  ops_confirmed_by?: number | null
  ops_confirmed_name?: string | null
  ops_confirmed_at?: string
  sales_confirmed_by?: number | null
  sales_confirmed_name?: string | null
  sales_confirmed_at?: string
  customer_confirmed_at?: string
  customer_confirmed_by?: number | null
  customer_confirmed_name?: string | null
  paid_at?: string
  completed_at?: string
  completed_by?: number | null
  completed_name?: string | null
  cancelled_at?: string
  cancelled_by?: number | null
  cancelled_name?: string | null
  created_by?: number | null
  created_by_name?: string | null
  created_at: string
  /** 明细文件生成状态 */
  detail_file_path?: string | null
  detail_file_status?: string
  /** 减免修改历史（按时间倒序） */
  discount_history?: DiscountHistory[]
  /** 结算账户客户 ID（代扣余额快照），null=用客户自身余额 */
  settlement_account_id?: number | null
  /** 结算账户客户名称 */
  settlement_account_name?: string | null
}

/** 减免修改历史记录 */
export interface DiscountHistory {
  id: number
  discount_amount: number
  discount_reason?: string
  discount_attachment?: string
  applied_at: string
  applied_by?: number | null
  applied_by_name?: string | null
}

/** 明细文件生成状态类型 */
export type DetailFileStatus = 'pending' | 'generating' | 'completed' | 'failed'

export function getInvoices(params?: {
  customer_id?: number
  keyword?: string
  status?: string
  industry_type?: string
  erp_system?: string
  manager_id?: string
  sales_manager_id?: string
  period_month?: string
  page?: number
  page_size?: number
}) {
  return api.get('/billing/invoices', { params })
}

export function getInvoice(id: number) {
  return api.get(`/billing/invoices/${id}`)
}

/** 批量查询结算单文件状态（轻量轮询接口） */
export function getInvoiceFileStatus(ids: number[]) {
  return api.get('/billing/invoices/file-status', { params: { ids: ids.join(',') } })
}

export interface GenerateInvoiceParams {
  customer_id: number
  period_start: string
  period_end: string
  items: InvoiceItem[]
}

export function generateInvoice(data: GenerateInvoiceParams) {
  return api.post('/billing/invoices/generate', data)
}

export interface CalculateInvoiceItemsParams {
  customer_id: number
  period_start: string
  period_end: string
}

export function calculateInvoiceItems(data: CalculateInvoiceItemsParams) {
  return api.post('/billing/invoices/calculate-items', data)
}

// ==================== 批量生成结算单 ====================

export interface BatchGenerateParams {
  pricing_type?: 'fixed' | 'tiered' | 'package'
  industry_type_ids?: number[]
  scale_levels?: string[]
  consume_levels?: string[]
  is_real_estate?: boolean
}

export interface PreviewBatchCustomer {
  id: number
  name: string
  manager_id: number | null
  sales_manager_id: number | null
  has_manager: boolean
  has_sales_manager: boolean
}

export interface PreviewBatchResult {
  total: number
  customers: PreviewBatchCustomer[]
}

export function previewBatchCustomers(data: BatchGenerateParams) {
  return api.post<PreviewBatchResult>('/billing/invoices/preview-batch', data)
}

export interface GenerateBatchParams extends BatchGenerateParams {
  period_start: string
  period_end: string
}

export interface BatchGenerateResult {
  success_count: number
  generated: Array<{
    customer_id: number
    name: string
    invoice_id: number
    invoice_no: string
    total_amount: number
  }>
  skipped: Array<{
    customer_id: number
    name: string
    reason: string
  }>
}

export function generateInvoicesBatch(data: GenerateBatchParams) {
  return api.post<BatchGenerateResult>('/billing/invoices/generate-batch', data)
}

/**
 * 导出批量生成结果明细（POST 回传 generated/skipped，后端组装 xlsx）。
 * 批量生成结果未落库，无法按条件重查，只能由前端回传本次结果。
 */
export function exportBatchGenerateResult(data: {
  generated: BatchGenerateResult['generated']
  skipped: BatchGenerateResult['skipped']
}) {
  return api.post('/billing/invoices/generate-batch/export', data, {
    responseType: 'blob',
    // 与 fetchExport 一致：后端同步 openpyxl 生成，放宽超时防前端先断
    timeout: LONG_RUNNING_REQUEST_TIMEOUT,
  })
}

// ==================== 多角色确认流程 ====================

export function confirmOps(invoiceId: number) {
  return api.post(`/billing/invoices/${invoiceId}/confirm-ops`)
}

export function confirmSales(invoiceId: number) {
  return api.post(`/billing/invoices/${invoiceId}/confirm-sales`)
}

/** 减免审批通过（审批意见可选） */
export function approveDiscount(invoiceId: number, comment?: string) {
  return api.post(`/billing/invoices/${invoiceId}/approve-discount`, comment ? { comment } : {})
}

/** 减免审批驳回（驳回理由必填） */
export function rejectDiscount(invoiceId: number, comment: string) {
  return api.post(`/billing/invoices/${invoiceId}/reject-discount`, { comment })
}

export function retryDeduction(invoiceId: number) {
  return api.post(`/billing/invoices/${invoiceId}/retry-deduction`)
}

export interface ApplyDiscountParams {
  discount_amount: number
  discount_reason?: string
  discount_attachment?: string
}

export function applyDiscount(invoiceId: number, data: ApplyDiscountParams) {
  return api.put(`/billing/invoices/${invoiceId}/discount`, data)
}

/** 移除减免（清空减免与审批信息；审批中移除会退回确认节点） */
export function removeInvoiceDiscount(invoiceId: number) {
  return api.delete(`/billing/invoices/${invoiceId}/discount`)
}

/** 修改结算单结算账户（代扣余额对象），null=清空用客户自身余额 */
export function updateInvoiceSettlementAccount(
  id: number,
  data: { settlement_account_id: number | null }
) {
  return api.put(`/billing/invoices/${id}/settlement-account`, data)
}

/**
 * 上传减免附件文件
 * 注意：不要手动设置 Content-Type，让浏览器自动生成包含 boundary 的 multipart 头
 */
export function uploadDiscountAttachment(file: File) {
  const formData = new FormData()
  formData.append('file', file)
  return api.post('/files/upload', formData)
}

export function submitInvoice(
  invoiceId: number,
  discount?: { discount_amount?: number; discount_reason?: string; discount_attachment?: string }
) {
  return api.post(`/billing/invoices/${invoiceId}/submit`, discount || {})
}

export function downloadInvoiceDetail(id: number) {
  return api.get(`/billing/invoices/${id}/download-detail`, { responseType: 'blob' })
}

export function regenerateInvoiceDetail(id: number) {
  return api.post(`/billing/invoices/${id}/regenerate-detail`)
}

export function getInvoiceDetailLogs(params?: {
  status?: string
  customer_id?: number
  page?: number
  page_size?: number
}) {
  return api.get('/billing/invoices/detail-logs', { params })
}

export function batchSubmitInvoices(ids: number[]) {
  return api.post('/billing/invoices/batch-submit', { ids })
}

export function batchCancelInvoices(ids: number[]) {
  return api.post('/billing/invoices/batch-cancel', { ids })
}

export function batchDeleteInvoices(ids: number[]) {
  return api.post('/billing/invoices/batch-delete', { ids })
}

export function regenerateDetailBatch(ids: number[]) {
  return api.post('/billing/invoices/regenerate-detail-batch', { ids })
}

/** 批量下载明细文件元数据：返回选中结算单的命名与状态，供前端预检跳过 + 文件命名 */
export function getBatchDownloadDetailMeta(ids: number[]) {
  return api.post('/billing/invoices/batch-download-detail', { ids })
}

export function confirmInvoice(invoiceId: number) {
  return api.post(`/billing/invoices/${invoiceId}/confirm`)
}

export function deleteInvoice(id: number) {
  return api.delete(`/billing/invoices/${id}`)
}

export function cancelInvoice(id: number) {
  return api.post(`/billing/invoices/${id}/cancel`)
}

/** 回退至上一步审核（回退理由必填）：pending_ops→draft / pending_sales→pending_ops */
export function rollbackInvoice(id: number, comment: string) {
  return api.post(`/billing/invoices/${id}/rollback`, { comment })
}

// 获取最近结算单（简化接口）
export function getRecentInvoices(limit: number = 10) {
  return getInvoices({ page: 1, page_size: limit })
}

// 导出结算单（传递筛选条件，与后端 /billing/invoices/export 端点参数对齐）
export function exportInvoices(params?: {
  customer_id?: number
  keyword?: string
  status?: string
  period_month?: string
  industry_type?: string
  erp_system?: string
  manager_id?: string
  sales_manager_id?: string
}) {
  // 同步 openpyxl 写盘，大导出会超过全局 15s 超时
  return fetchExport('/billing/invoices/export', params)
}

// ==================== 余额趋势 ====================

export interface BalanceTrendItem {
  month: string
  total_amount: number
  real_amount: number
  bonus_amount: number
}

export function getBalanceTrend(customerId: number, months: number = 6) {
  return api.get(`/billing/customers/${customerId}/balance-trend`, { params: { months } })
}

// ==================== 余额导入 ====================

export function importBalances(file: File, dryRun = false) {
  return importFile(`/billing/import${dryRun ? '?dry_run=true' : ''}`, file)
}

export function downloadBalanceImportTemplate() {
  return fetchImportTemplate('/billing/import-template')
}

// ==================== 包年套餐管理 ====================

export interface PackagePlan {
  id: number
  name: string
  package_type: string
  device_type?: string
  layer_type?: string
  is_unlimited: boolean
  limit_count?: number | null
  base_fee: number
  /** 超额单价（限量套餐超出 limit_count 后的每单位用量价格） */
  over_limit_unit_price?: number | null
  description?: string
  status: 'active' | 'inactive'
  created_at?: string
  updated_at?: string
}

export function getPackagePlans(params?: {
  keyword?: string
  status?: string
  is_unlimited?: string
  page?: number
  page_size?: number
}) {
  return api.get('/billing/package-plans', { params })
}

export function getPackagePlan(id: number) {
  return api.get(`/billing/package-plans/${id}`)
}

export function createPackagePlan(data: Partial<PackagePlan>) {
  return api.post('/billing/package-plans', data)
}

export function updatePackagePlan(id: number, data: Partial<PackagePlan>) {
  return api.put(`/billing/package-plans/${id}`, data)
}

export function deletePackagePlan(id: number) {
  return api.delete(`/billing/package-plans/${id}`)
}

// ==================== 余额导出 ====================

export function exportBalances(params?: BalanceQueryParams) {
  // 导出为同步生成（含近 30 天消费聚合 + openpyxl），大导出耗时可能超过全局 15s 超时，
  // 单独放宽超时避免前端在服务端仍在处理时中断。
  return fetchExport('/billing/balances/export', params)
}

// ==================== 计费规则导入导出 ====================

export function importPricingRules(file: File, dryRun = false) {
  return importFile(`/billing/pricing-rules/import${dryRun ? '?dry_run=true' : ''}`, file)
}

export function downloadPricingRuleTemplate() {
  return fetchImportTemplate('/billing/pricing-rules/import-template')
}

export function exportPricingRules(params?: {
  customer_id?: number
  keyword?: string
  device_type?: string
  layer_type?: string
  pricing_type?: string
}) {
  return fetchExport('/billing/pricing-rules/export', params)
}

// ==================== 包年套餐导入导出 ====================

export function importPackagePlans(file: File, dryRun = false) {
  return importFile(`/billing/package-plans/import${dryRun ? '?dry_run=true' : ''}`, file)
}

export function downloadPackagePlanTemplate() {
  return fetchImportTemplate('/billing/package-plans/import-template')
}

export function exportPackagePlans(params?: {
  keyword?: string
  status?: string
  is_unlimited?: string
}) {
  return fetchExport('/billing/package-plans/export', params)
}

// ==================== 结算单导入 ====================

export function importInvoices(file: File, dryRun = false) {
  return importFile(`/billing/invoices/import${dryRun ? '?dry_run=true' : ''}`, file)
}

export function downloadInvoiceTemplate() {
  return fetchImportTemplate('/billing/invoices/import-template')
}
