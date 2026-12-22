import api from './index'
import { fetchExport } from './_excel'

// ==================== 消耗分析 ====================

export interface ConsumptionTrendItem {
  date: string
  order_count: number
  cost: number
  year?: number
  month?: number
  period?: string
  total_amount?: number
}

export function getConsumptionTrend(params?: {
  start_date?: string
  end_date?: string
  customer_id?: number
  keyword?: string
  metric?: 'cost' | 'order_count'
  account_type?: string
  is_real_estate?: boolean
  industry?: string
  scale_level?: string
  consume_level?: string
  erp_system?: string
  manager_id?: number
  sales_manager_id?: number
  force_refresh?: boolean
}) {
  return api.get('/analytics/consumption/trend', { params })
}

export interface TopCustomer {
  customer_id: number
  customer_name: string
  order_count: number
  cost: number
  company_id: string
  total_amount?: number
}

export interface TopCustomerResponse {
  code: number
  message: string
  data: TopCustomer[]
  /** 周期内有消耗的客户数 */
  active_customers: number
  /** 当前筛选下客户总数（默认账号类型为正式账号） */
  total_customers: number
}

export function getTopCustomers(params?: {
  start_date?: string
  end_date?: string
  limit?: number
  metric?: 'cost' | 'order_count'
  keyword?: string
  account_type?: string
  is_real_estate?: boolean
  industry?: string
  scale_level?: string
  consume_level?: string
  erp_system?: string
  manager_id?: number
  sales_manager_id?: number
  force_refresh?: boolean
}) {
  return api.get('/analytics/consumption/top', {
    params,
  }) as unknown as Promise<TopCustomerResponse>
}

export interface DeviceDistributionItem {
  device_type: string
  order_count: number
  cost: number
  order_count_percentage: number
  cost_percentage: number
  total_quantity?: number
  total_amount?: number
}

export function getDeviceDistribution(params?: {
  start_date?: string
  end_date?: string
  customer_id?: number
  keyword?: string
  metric?: 'cost' | 'order_count'
  account_type?: string
  is_real_estate?: boolean
  industry?: string
  scale_level?: string
  consume_level?: string
  erp_system?: string
  manager_id?: number
  sales_manager_id?: number
  force_refresh?: boolean
}) {
  return api.get('/analytics/consumption/device-distribution', { params })
}

export interface SyncConsumptionResponse {
  code: number
  message: string
  data: {
    order_sync: {
      success: number
      failed: number
      skipped: number
      message: string
    }
    cost_calc: {
      total_customers: number
      calculated: number
      no_rule: number
    }
  }
}

export function manualSyncConsumption(): Promise<SyncConsumptionResponse> {
  return api.post('/analytics/consumption/sync')
}

// ==================== 回款分析 ====================

export interface PaymentAnalysis {
  total_invoiced: number
  total_discount: number
  total_final: number
  total_paid: number
  completion_rate: number
  difference: number
}

export function getPaymentAnalysis(params?: {
  start_date?: string
  end_date?: string
  keyword?: string
  customer_id?: number
  account_type?: string
  industry?: string
  scale_level?: string
  consume_level?: string
  manager_id?: number
  sales_manager_id?: number
  force_refresh?: boolean
}) {
  return api.get('/analytics/payment/analysis', { params })
}

export interface PaymentTrendItem {
  period: string
  invoiced: number
  discount: number
  paid: number
  completion_rate: number
}

export function getPaymentTrend(params?: {
  months?: number
  keyword?: string
  customer_id?: number
  account_type?: string
  industry?: string
  scale_level?: string
  consume_level?: string
  manager_id?: number
  sales_manager_id?: number
  force_refresh?: boolean
}) {
  return api.get('/analytics/payment/trend', { params })
}

export interface InvoiceStatusStats {
  name: string
  count: number
  percentage: number
  total_amount: number
}

export function getInvoiceStatusStats(params?: {
  start_date?: string
  end_date?: string
  keyword?: string
  customer_id?: number
  account_type?: string
  industry?: string
  scale_level?: string
  consume_level?: string
  manager_id?: number
  sales_manager_id?: number
  force_refresh?: boolean
}) {
  return api.get('/analytics/payment/invoice-status', { params })
}

// ==================== 健康度分析 ====================

export interface HealthStats {
  total_customers: number
  active_customers: number
  inactive_customers: number
  warning_customers: number
  churn_risk_customers: number
  active_rate: number
}

export function getHealthStats(params?: { force_refresh?: boolean }) {
  return api.get('/analytics/health/stats', { params })
}

export interface WarningCustomer {
  customer_id: number
  company_id: string
  customer_name: string
  total_amount: number
  real_amount: number
  bonus_amount: number
  manager_name: string
}

export function getWarningList(params?: { threshold?: number; force_refresh?: boolean }) {
  return api.get('/analytics/health/warning-list', { params })
}

export interface InactiveCustomer {
  customer_id: number
  company_id: string
  customer_name: string
  manager_name: string
  days: number
  last_consumption_date?: string
  days_inactive?: number
}

export function getInactiveList(params?: { days?: number; force_refresh?: boolean }) {
  return api.get('/analytics/health/inactive-list', { params })
}

// ==================== 画像分析 ====================

export interface IndustryDistributionItem {
  industry: string
  count: number
  percentage: number
}

export function getIndustryDistribution(params?: { force_refresh?: boolean }) {
  return api.get('/analytics/profile/industry', { params })
}

export interface ScaleLevelStatsItem {
  scale_level: string
  count: number
  percentage: number
}

export function getScaleStats(params?: { force_refresh?: boolean }) {
  return api.get('/analytics/profile/scale', { params })
}

export interface ConsumeLevelStatsItem {
  consume_level: string
  count: number
  percentage: number
}

export function getConsumeLevelStats(params?: { force_refresh?: boolean }) {
  return api.get('/analytics/profile/consume-level', { params })
}

export interface RealEstateStats {
  total_customers: number
  real_estate_customers: number
  non_real_estate_customers: number
  real_estate_percentage: number
  profile_count: number
  profile_coverage_rate: number
}

export function getRealEstateStats(params?: { force_refresh?: boolean }) {
  return api.get('/analytics/profile/real-estate', { params })
}

export interface RealEstateIndustryItem {
  industry: string
  count: number
  percentage: number
}

export function getRealEstateIndustryStats(params?: { force_refresh?: boolean }) {
  return api.get('/analytics/profile/real-estate-industry', { params })
}

// ==================== 预测消费 ====================

export interface ConsumptionForecast {
  customer_id: number
  customer_name: string
  company_id: string
  device_type: string
  estimated_usage: number
  unit_price: number
  forecast_amount: number
  forecast_method:
    | 'historical_hold'
    | 'moving_average'
    | 'amount_average'
    | 'amount_hold'
    | 'settlement_average'
    | 'cold_start'
    | 'trimmed'
    | 'dormant'
  is_active: boolean
  consume_level: string
  seasonal_factor?: number
  row_id?: string
}

export interface ForecastSummary {
  total_forecast: number
  /** 所选年份全年合计：已结束月实盘 + 当前月 max(模型, 实盘) + 未来月预测 */
  year_forecast: number
  actual_this_month: number
  month_over_month_change: number
  active_customer_count: number
  total_customer_count: number
  confidence: 'low' | 'medium' | 'high'
}

export interface ForecastTrendItem {
  month: string
  actual: number | null
  forecast: number
  is_actual: boolean
  /** 月份相对当前 CST 月的位置，决定 tooltip 口径文案 */
  month_status: 'past' | 'current' | 'future'
  /** 活跃客户基准月金额合计；已结束月为 null */
  base_total: number | null
  /** 按基准金额加权的平均季节因子 = 预测合计 / 基准合计；已结束月为 null */
  season_factor: number | null
  /** 参与预测的活跃客户数（去重客户）；已结束月为 null */
  active_customer_count: number | null
}

export interface UnitPriceItem {
  device_type: string
  unit_price: number
}

export interface DataReadiness {
  months_with_data: number
  total_months_target: number
  customer_coverage_pct: number
  confidence: 'low' | 'medium' | 'high'
  earliest_data_month: string | null
  latest_data_month: string | null
}

export interface ForecastParams {
  year?: number
  month?: number
  keyword?: string
  device_type?: string
  force_refresh?: boolean
}

export function getConsumptionForecast(params?: ForecastParams) {
  return api.get<{ forecasts: ConsumptionForecast[]; summary: ForecastSummary }>(
    '/analytics/consumption/forecast',
    { params }
  )
}

export function getConsumptionForecastTrend(params?: {
  year?: number
  month?: number
  keyword?: string
  device_type?: string
  force_refresh?: boolean
  apply_to?: 'all' | 'future_only'
  forecast_months?: number
  forecast_until?: string
}) {
  return api.get<ForecastTrendItem[]>('/analytics/consumption/forecast-trend', { params })
}

export function getDataReadiness() {
  return api.get<DataReadiness>('/analytics/consumption/data-readiness')
}

export function getPriceConfig() {
  return api.get<UnitPriceItem[]>('/analytics/consumption/price-config')
}

export function updatePriceConfig(prices: Record<string, number>) {
  return api.put<{ prices: Record<string, number> }>('/analytics/consumption/price-config', {
    prices,
  })
}

// 兼容：旧预测回款接口（保留一个版本周期）
export interface PaymentPrediction {
  customer_id: number
  customer_name: string
  company_id: string
  device_type: string
  quantity: number
  pricing_type: string
  predicted_amount: number
}

export interface PredictionSummary {
  total_predicted: number
  confirmed_amount: number
  pending_amount: number
  completion_rate: number
  predicted_customers: number
}

export interface PredictionTrendItem {
  month: string
  predicted: number
  actual: number
}

export function getMonthlyPrediction(params?: {
  year?: number
  month?: number
  keyword?: string
  force_refresh?: boolean
}) {
  return api.get<{ predictions: PaymentPrediction[]; summary: PredictionSummary }>(
    '/analytics/prediction/monthly',
    { params }
  )
}

export function getPredictionTrend(params?: { year?: number; force_refresh?: boolean }) {
  return api.get<PredictionTrendItem[]>('/analytics/prediction/trend', { params })
}

// ==================== 首页仪表盘 ====================

export interface DashboardStats {
  total_customers: number
  key_customers: number
  total_balance: number
  real_balance: number
  bonus_balance: number
  month_invoice_count: number
  pending_confirmation: number
  month_consumption: number
  /** 低余额客户数（total_amount < 1000，与余额预警页口径一致） */
  low_balance_count: number
  /** 待回款金额（应收净额 - 已回款） */
  pending_payment_amount: number
  /** 待回款单数（审批确认链路中的未结单） */
  pending_payment_count: number
  /** 最近 30 条同步任务成功率（0-1；无记录为 null） */
  sync_success_rate: number | null
  /** 近 7 天异常同步任务数（partial/failed） */
  abnormal_task_count: number
  /** 最近同步时间（%Y-%m-%d %H:%M:%S；无记录为 null） */
  last_sync_time: string | null
  /** 下次计划同步时间（未启用排程为 null） */
  next_sync_time: string | null
  /** 活跃客户较上月环比（%）；上月无数据为 null */
  total_customers_mom_pct: number | null
  /** 本月消耗较上月环比（%）；上月无消耗为 null */
  month_consumption_mom_pct: number | null
}

export function getDashboardStats() {
  return api.get<DashboardStats>('/analytics/dashboard/stats')
}

// ==================== 首页仪表盘待办（行动中心） ====================

export interface DashboardTodo {
  id: string
  title: string
  count: number
  amount: number
  urgency: number
  priority: 'high' | 'medium' | 'low'
  action_url: string
  due: string | null
}

export function getDashboardTodos() {
  return api.get<DashboardTodo[]>('/analytics/dashboard/todos')
}

// ==================== 客户健康度 ====================

export interface CustomerHealthScore {
  customer_id: number
  customer_name: string
  score: number | null
  health_score: number | null
  health_level: string | null
  level: string | null
  risk_factors: string[]
  suggestions: string[]
}

export function getCustomerHealthScore(customerId: number) {
  return api.get(`/analytics/health/customers/${customerId}/score`)
}

// ==================== 优先跟进客户 ====================

export interface PriorityCustomer {
  id: number
  name: string
  health: string
  health_class: string
  consumption: string
  balance_days: string
  risk: string
  manager: string
}

export function getPriorityCustomers(limit = 20) {
  return api.get('/analytics/priority-customers', { params: { limit } })
}

// ==================== 首页仪表盘多指标趋势 ====================

export type DashboardTrendMetric = 'consumption' | 'payment' | 'customer_count' | 'health'

export interface DashboardTrendResponse {
  dates: string[]
  values: number[]
  metric: DashboardTrendMetric
}

export function getDashboardTrend(params?: {
  metric?: DashboardTrendMetric
  months?: number
  force_refresh?: boolean
}) {
  return api.get<DashboardTrendResponse>('/analytics/dashboard/trend', { params })
}

// ==================== 健康度预警导出 ====================

/** 导出健康度预警清单（后端权限码 analytics:export；数据范围受服务端可见性强制） */
export function exportHealthWarningList(params?: { threshold?: number }) {
  return fetchExport('/analytics/health/export', params)
}
