import { Page, expect } from '@playwright/test'
import * as http from 'http'

/**
 * 客户管理 E2E 测试公共工具
 *
 * 提供：
 * - API 数据准备（通过 Node.js HTTP 调用后端 API）
 * - UI 交互辅助函数（Arco Design 组件操作）
 * - 通用断言和选择器
 */

// ===================== 常量 =====================

export const TEST_CONFIG = {
  apiHost: 'localhost',
  apiPort: 8000,
  apiBase: '/api/v1',
  adminUsername: 'admin',
  adminPassword: 'admin123',
}

/**
 * 顶栏全局搜索（GlobalSearch.vue + AppHeader.vue）E2E DOM 契约。
 *
 * 组件重构时只改这里，避免选择器散落在多个 spec（2026-12-07 定时 Full E2E
 * 8 例因 `.search` 旧类名漂移失败）。语义属性（role/aria-label）优先，
 * 类名仅用于样式断言。
 */
export const GLOBAL_SEARCH_SELECTORS = {
  /** 搜索容器：role="search" + aria-label="全局搜索" */
  container: '.global-search',
  /** 输入框（role="combobox"），`/` 快捷键聚焦 */
  input: '.global-search input',
  /** 圆角 14px 的搜索框 */
  box: '.global-search .search-box',
  /** 结果面板（role="listbox"） */
  panel: '.search-panel',
  /** ≤640px 换行全宽的顶栏搜索容器（AppHeader 传入的类） */
  header: '.header-search',
} as const

/** 生成唯一的测试公司 ID（避免冲突）— company_id 在数据库中为 INTEGER (int32) 类型，最大值 2147483647 */
export function generateTestCompanyId(_suffix: string = ''): number {
  // 使用时间戳后6位 + 随机4位，确保在 int32 范围内（最大 ~999999999）
  const timestamp = Date.now() % 1000000
  const random = Math.floor(Math.random() * 9000) + 1000
  return timestamp * 1000 + random
}

/** 生成唯一的测试客户名称 */
export function generateTestCustomerName(suffix: string = ''): string {
  const timestamp = Date.now()
  return `测试客户_${timestamp}${suffix ? '_' + suffix : ''}`
}

// ===================== Node.js HTTP 工具 =====================

/** 发起 HTTP 请求到后端 API */
function apiRequest(
  method: string,
  path: string,
  body?: Record<string, unknown>,
  headers?: Record<string, string>
): Promise<{ status: number; data: Record<string, unknown> }> {
  return new Promise((resolve, reject) => {
    const options: http.RequestOptions = {
      hostname: TEST_CONFIG.apiHost,
      port: TEST_CONFIG.apiPort,
      path,
      method,
      headers: {
        'Content-Type': 'application/json',
        ...headers,
      },
    }

    const req = http.request(options, (res) => {
      let data = ''
      res.on('data', (chunk) => (data += chunk))
      res.on('end', () => {
        try {
          resolve({ status: res.statusCode || 0, data: JSON.parse(data) })
        } catch {
          resolve({ status: res.statusCode || 0, data: { raw: data } })
        }
      })
    })

    req.on('error', reject)
    req.setTimeout(15000, () => {
      req.destroy()
      reject(new Error('Request timeout'))
    })

    if (body) {
      req.write(JSON.stringify(body))
    }
    req.end()
  })
}

// ===================== API 数据准备 =====================

/** 通过后端 API 登录并获取 JWT Token */
export async function apiLogin(): Promise<string> {
  const { data } = await apiRequest('POST', `${TEST_CONFIG.apiBase}/auth/login`, {
    username: TEST_CONFIG.adminUsername,
    password: TEST_CONFIG.adminPassword,
  })

  if (data.code !== 0) {
    throw new Error(`API 登录失败: ${data.message || JSON.stringify(data)}`)
  }

  return data.data?.access_token || data.data?.token
}

/** 通过后端 API 创建测试客户 */
export async function apiCreateCustomer(
  token: string,
  data: {
    company_id: number
    name: string
    email?: string
    account_type?: string
    industry?: string
    industry_type_id?: number
    settlement_type?: string
    settlement_cycle?: string
    is_key_customer?: boolean
    manager_id?: number
  }
): Promise<Record<string, unknown>> {
  const { status, data: response } = await apiRequest(
    'POST',
    `${TEST_CONFIG.apiBase}/customers`,
    data,
    { Authorization: `Bearer ${token}` }
  )

  if (status !== 201 && status !== 200) {
    throw new Error(`API 创建客户失败: ${status} - ${JSON.stringify(response)}`)
  }

  return response
}

/** 通过后端 API 删除客户（软删除） */
export async function apiDeleteCustomer(token: string, customerId: number): Promise<void> {
  await apiRequest('DELETE', `${TEST_CONFIG.apiBase}/customers/${customerId}`, undefined, {
    Authorization: `Bearer ${token}`,
  })
}

/** 通过后端 API 获取客户列表 */
export async function apiGetCustomers(
  token: string,
  params: Record<string, string> = {}
): Promise<Record<string, unknown>> {
  const query = new URLSearchParams(params).toString()
  const path = `${TEST_CONFIG.apiBase}/customers${query ? '?' + query : ''}`

  const { data } = await apiRequest('GET', path, undefined, {
    Authorization: `Bearer ${token}`,
  })

  return data
}

/** 通过后端 API 给指定客户充值 */
export async function apiRecharge(
  token: string,
  customerId: number,
  realAmount: number = 1000,
  bonusAmount: number = 0
): Promise<Record<string, unknown>> {
  const { status, data: response } = await apiRequest(
    'POST',
    `${TEST_CONFIG.apiBase}/billing/recharge`,
    {
      customer_id: customerId,
      real_amount: realAmount,
      bonus_amount: bonusAmount,
      remark: 'E2E 测试充值',
    },
    { Authorization: `Bearer ${token}` }
  )

  if (status !== 201 && status !== 200) {
    throw new Error(`API 充值失败: ${status} - ${JSON.stringify(response)}`)
  }

  return response
}

/** 通过后端 API 更新客户字段 */
export async function apiUpdateCustomer(
  token: string,
  customerId: number,
  data: Record<string, unknown>
): Promise<Record<string, unknown>> {
  const { status, data: response } = await apiRequest(
    'PUT',
    `${TEST_CONFIG.apiBase}/customers/${customerId}`,
    data,
    { Authorization: `Bearer ${token}` }
  )

  if (status !== 200) {
    throw new Error(`API 更新客户失败: ${status} - ${JSON.stringify(response)}`)
  }

  return response
}

// ===================== UI 交互辅助函数 =====================

/** 通过后端 API 创建标签（用于需要标签数据的用例前置准备） */
export async function apiCreateTag(
  token: string,
  data: {
    name: string
    type: 'customer' | 'profile'
    category?: string
  }
): Promise<Record<string, unknown>> {
  const { status, data: response } = await apiRequest('POST', `${TEST_CONFIG.apiBase}/tags`, data, {
    Authorization: `Bearer ${token}`,
  })

  if (status !== 200 && status !== 201) {
    throw new Error(`API 创建标签失败: ${status} - ${JSON.stringify(response)}`)
  }

  return response
}

/** 通过后端 API 创建/更新客户画像（规模等级、消费等级等） */
export async function apiUpdateCustomerProfile(
  token: string,
  customerId: number,
  data: {
    scale_level?: string
    consume_level?: string
    industry?: string
    is_real_estate?: boolean
    description?: string
  }
): Promise<Record<string, unknown>> {
  const { status, data: response } = await apiRequest(
    'PUT',
    `${TEST_CONFIG.apiBase}/customers/${customerId}/profile`,
    data,
    { Authorization: `Bearer ${token}` }
  )

  if (status !== 200 && status !== 201) {
    throw new Error(`API 更新客户画像失败: ${status} - ${JSON.stringify(response)}`)
  }

  return response
}

/** 通过后端 API 生成结算单（默认生成 draft 状态，用于需要草稿结算单的用例前置准备） */
export async function apiGenerateInvoice(
  token: string,
  data: {
    customer_id: number
    period_start: string
    period_end: string
    items?: Array<Record<string, unknown>>
  }
): Promise<Record<string, unknown>> {
  const { status, data: response } = await apiRequest(
    'POST',
    `${TEST_CONFIG.apiBase}/billing/invoices/generate`,
    data,
    { Authorization: `Bearer ${token}` }
  )

  if (status !== 200 && status !== 201) {
    throw new Error(`API 生成结算单失败: ${status} - ${JSON.stringify(response)}`)
  }

  return response
}

/** 登录到应用（UI 方式） */
export async function uiLogin(page: Page): Promise<void> {
  // 快速路径：global-setup 已通过 storageState 注入登录态（省去每用例 2-3 秒登录开销）。
  // 注意用 localStorage 中的 token 判断，而非 URL：goto('/') 后的重定向是异步的，
  // 此刻 page.url() 可能尚未变化，据此判断会误跳过登录。
  await page.goto('/', { waitUntil: 'domcontentloaded', timeout: 30000 })
  const hasToken = await page.evaluate(() => Boolean(localStorage.getItem('access_token')))

  if (!hasToken) {
    // 回退路径：storageState 缺失或失效时执行完整登录（保持原有「确保已登录」语义）
    // 先拦截公告接口：登录后 Dashboard 挂载即请求，写已读键的时序在 CI 上会输给接口返回
    await stubSystemUpdates(page)
    await page.goto('/login', { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForSelector('input[field="username"], input[type="text"]', { timeout: 10000 })
    await page.fill('input[field="username"], input[type="text"]', TEST_CONFIG.adminUsername)
    await page.fill('input[field="password"], input[type="password"]', TEST_CONFIG.adminPassword)
    // 勾选「记住我」：勾选后 token 才写入 localStorage，storageState 才能保存并复用登录态
    await page.locator('label.arco-checkbox', { hasText: '记住我' }).click()
    await page.click('button[type="submit"], button:has-text("登录")')
    await page.waitForURL(/\/$|\/customers/, { timeout: 30000, waitUntil: 'domcontentloaded' })
  }

  // 预写公告「已读」键：Dashboard 是 `/` 布局父组件，所有业务路由都会触发其公告
  // 请求，弹窗的全屏遮罩会拦截后续所有点击
  await suppressUpgradeAnnouncement(page)

  // 等待应用外壳渲染完成（替代原先登录后的固定 1s 等待，更快且更稳）
  await page
    .waitForSelector('nav[role="navigation"], header, .arco-layout', { timeout: 15000 })
    .catch(() => {})
}

/**
 * 阻止系统升级公告弹窗出现
 *
 * Dashboard 是 `/` 布局父组件，customers / billing 等所有需登录路由都是它的
 * children，故其 onMounted 的公告请求在每个页面都会触发。公告弹窗
 * mask-closable=false 的全屏遮罩会拦截页面所有指针事件，使依赖点击的业务用例
 * 超时。E2E 不关心公告本身，故按组件的「用户 × 浏览器」已读口径预写
 * localStorage 键（取一个远未来的 ISO UTC 串，词法比较必然 ≥ 最新部署时间），
 * 使弹窗不再弹出——比「等弹窗出现再点关闭」更快且无时序窗口。
 *
 * 时序至关重要：必须在「公告接口返回之前」写键——一旦请求返回并发现 lastRead
 * 为空就会弹窗，弹窗出现后写键无法关闭它。故应在导航到目标页（waitForURL 达成）
 * 之后、waitForLoadState('networkidle') 之前调用：waitForURL 达成时 Dashboard
 * 已 onMounted 且已发起出站请求（GitHub 匿名请求可达数秒），此时立即写键仍赶在
 * 请求返回之前。切勿放在 networkidle 之后——networkidle 本就要等该请求结束才达成，
 * 此时弹窗早已弹出。
 */
export async function suppressUpgradeAnnouncement(page: Page): Promise<void> {
  await page.evaluate(() => {
    const raw = localStorage.getItem('user_info')
    if (!raw) return
    let uid: number | undefined
    try {
      const parsed: unknown = JSON.parse(raw)
      if (parsed !== null && typeof parsed === 'object' && 'id' in parsed) {
        const id: unknown = parsed.id
        if (typeof id === 'number') uid = id
      }
    } catch {
      return
    }
    if (uid === undefined) return
    // 9999 年：任何真实部署时间词法上都小于它
    localStorage.setItem(`upgrade_announcement_last_read_${uid}`, '9999-12-31T23:59:59Z')
  })
}

/**
 * 拦截系统升级公告接口返回空列表 —— 从源头阻止公告弹窗。
 *
 * 必须在页面导航前调用（`page.route` 只对后续请求生效）。用于「空 storageState
 * 自行登录」的测试：登录后 Dashboard 挂载才请求 `/system/updates`，而
 * `suppressUpgradeAnnouncement` 写已读键在 `waitForURL` 之后；CI 上接口返回快于
 * 写键时弹窗已弹出，全屏遮罩拦截后续点击（2026-12-28 nightly `test_responsive`
 * 6 例 `locator.click` 超时）。route 拦截无时序竞态，作为主防线。
 */
export async function stubSystemUpdates(page: Page): Promise<void> {
  await page.route('**/api/v1/system/updates', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ code: 0, message: 'success', data: { updates: [] } }),
    })
  )
}

/** 等待 Arco Design 消息提示出现并验证 */
export async function waitForMessage(
  page: Page,
  type: 'success' | 'error' | 'warning' | 'info',
  timeout: number = 10000
): Promise<void> {
  const selector = `.arco-message-${type}`
  await page.waitForSelector(selector, { timeout, state: 'visible' })
}

/** 获取当前可见的 Modal 定位器（使用 Playwright :visible 引擎，取最后一个打开的弹窗） */
export function getVisibleModal(page: Page) {
  return page.locator('.arco-modal:visible').last()
}

/** 等待 Arco Design Modal 对话框出现 */
export async function waitForModal(page: Page, timeout: number = 10000): Promise<void> {
  await page.locator('.arco-modal:visible').first().waitFor({ state: 'visible', timeout })
}

/** 关闭当前打开的 Modal */
export async function closeModal(page: Page): Promise<void> {
  const modal = page.locator('.arco-modal:visible').last()
  const cancelBtn = modal.locator('.arco-modal-footer button:has-text("取消")')
  if (await cancelBtn.isVisible({ timeout: 2000 }).catch(() => false)) {
    await cancelBtn.click()
  } else {
    const closeBtn = modal.locator('.arco-modal-close-btn')
    if (await closeBtn.isVisible({ timeout: 2000 }).catch(() => false)) {
      await closeBtn.click()
    } else {
      await page.keyboard.press('Escape')
    }
  }
  await page
    .locator('.arco-modal:visible')
    .waitFor({ state: 'hidden', timeout: 5000 })
    .catch(() => {})
}

/** 在 Arco Design Select 中选择选项（通过文本） */
export async function selectOptionByText(
  page: Page,
  selectSelector: string,
  optionText: string
): Promise<void> {
  const select = page.locator(selectSelector)
  await select.click()
  await page.waitForTimeout(300)

  const option = page.locator('.arco-select-option', { hasText: optionText })
  await option.waitFor({ state: 'visible', timeout: 5000 })
  await option.click()
  await page.waitForTimeout(300)
}

/** 填写 Arco Design 表单字段（自动限定在可见弹窗内） */
export async function fillFormField(page: Page, label: string, value: string): Promise<void> {
  // 优先在可见弹窗中查找表单项
  const modalFormItem = page.locator('.arco-modal:visible .arco-form-item', {
    has: page.locator(`text=${label}`),
  })
  const modalCount = await modalFormItem.count()

  let formItem
  if (modalCount > 0) {
    formItem = modalFormItem.first()
  } else {
    // 回退到全页面查找
    formItem = page.locator('.arco-form-item', { has: page.locator(`text=${label}`) }).first()
  }

  const input = formItem.locator('input:not([type="hidden"])').first()

  if (await input.isVisible({ timeout: 2000 })) {
    await input.fill(value)
    return
  }

  const textarea = formItem.locator('textarea').first()
  if (await textarea.isVisible({ timeout: 2000 })) {
    await textarea.fill(value)
    return
  }

  throw new Error(`未找到表单项 "${label}" 的输入控件`)
}

/** 等待表格加载完成（支持 Arco 表格、自定义表格、空表状态） */
export async function waitForTableLoaded(page: Page, timeout: number = 15000): Promise<void> {
  // 等待加载动画消失（Arco 表格）
  await page
    .waitForSelector('.arco-table .arco-spin-loading', {
      state: 'hidden',
      timeout,
    })
    .catch(() => {})

  // 等待自定义表格的 loading 状态消失（DataTable 迁移后由 .arco-spin 承载）
  await page
    .waitForSelector('.loading-state, .arco-spin-loading', {
      state: 'hidden',
      timeout,
    })
    .catch(() => {})

  // 等待表格 body 存在（Arco 表格 或 自定义表格）
  await page.waitForSelector('.arco-table tbody, .table-section tbody', { timeout }).catch(() => {})

  // 额外等待，确保数据渲染完成
  await page.waitForTimeout(500).catch(() => {})
}

/** 获取表格中的数据行数 */
export async function getTableRowCount(page: Page): Promise<number> {
  return page.locator('.arco-table tbody tr').count()
}

/**
 * 勾选表格行（默认第一行）。
 *
 * Arco 的 input.arco-checkbox-target 被样式压成 0×0（`width/height: 0; opacity: 0`），
 * Playwright 判定为「not visible」而 click 必然超时；必须点可见的 label 容器
 * `.arco-checkbox`，由它代理触发内部 input。
 */
export async function clickRowCheckbox(page: Page, rowIndex: number = 0): Promise<void> {
  await page
    .locator('.table-section tbody tr')
    .nth(rowIndex)
    .locator('label.arco-checkbox')
    .first()
    .click()
}

// ===================== 通用断言 =====================

/** 断言表格中至少有一行包含指定文本（支持 Arco 表格和自定义表格） */
export async function expectTableRowContains(
  page: Page,
  text: string,
  timeout: number = 15000
): Promise<void> {
  await waitForTableLoaded(page)
  const matchingRows = page.locator('.arco-table tbody tr, .table-section tbody tr', {
    hasText: text,
  })
  await expect(matchingRows.first()).toBeVisible({ timeout })
}

/** 清除筛选器（行业、账号类型等默认筛选） */
export async function clearFilters(page: Page): Promise<void> {
  // 清除「账号类型」筛选（单选 FilterDropdown）
  const accountTypeTrigger = page
    .locator('.filter-dropdown', { hasText: '账号类型' })
    .locator('.filter-trigger')
  if (await accountTypeTrigger.isVisible({ timeout: 2000 }).catch(() => false)) {
    await accountTypeTrigger.click()
    await page.waitForTimeout(300)
    // 点击「全部」选项
    const allOption = page.locator('.filter-panel .filter-option', { hasText: '全部' }).first()
    if (await allOption.isVisible({ timeout: 2000 }).catch(() => false)) {
      await allOption.click()
      await page.waitForTimeout(300)
    }
  }

  // 清除「行业」筛选（多选 FilterDropdown）
  const industryTrigger = page
    .locator('.filter-dropdown', { hasText: '行业' })
    .locator('.filter-trigger')
  if (await industryTrigger.isVisible({ timeout: 2000 }).catch(() => false)) {
    await industryTrigger.click()
    await page.waitForTimeout(300)
    // 点击「全部」选项
    const allOption = page.locator('.filter-panel .filter-option', { hasText: '全部' }).first()
    if (await allOption.isVisible({ timeout: 2000 }).catch(() => false)) {
      await allOption.click()
      await page.waitForTimeout(300)
    }
    // 多选需要点击「确认」
    const confirmBtn = page.locator('.filter-panel .btn-confirm').first()
    if (await confirmBtn.isVisible({ timeout: 2000 }).catch(() => false)) {
      await confirmBtn.click()
      await page.waitForTimeout(300)
    }
  }
}

/** 搜索客户（填入关键词并点击筛选按钮） */
export async function searchCustomer(page: Page, keyword: string): Promise<void> {
  // 使用更精确的选择器：客户列表筛选区域的搜索框（排除全局搜索框）
  const searchInput = page
    .locator('.filters-container input[placeholder*="搜索"], .filters input[placeholder*="搜索"]')
    .first()

  // 清空输入框
  await searchInput.click()
  await searchInput.fill('')

  // 逐字符输入，确保 Vue v-model 正确响应
  await searchInput.pressSequentially(keyword, { delay: 30 })

  // 等待 debounce（300ms）和联想请求完成
  await page.waitForTimeout(1000)

  // 点击页面标题区域关闭联想下拉框（不使用 Escape，因为组件不监听 Escape）
  await page
    .locator('h1')
    .first()
    .click()
    .catch(() => {})
  await page.waitForTimeout(500)

  // 点击筛选按钮（此时联想框已关闭，不需要 force）
  await page
    .locator('.filters-container button:has-text("筛选"), .filters-actions button:has-text("筛选")')
    .first()
    .click()
  await waitForTableLoaded(page)
}

/** 断言 Arco Design 消息提示出现 */
export async function expectMessage(
  page: Page,
  type: 'success' | 'error' | 'warning' | 'info',
  text?: string
): Promise<void> {
  const message = page.locator(`.arco-message-${type}`)
  await expect(message.first()).toBeVisible()
  if (text) {
    await expect(message.filter({ hasText: text }).first()).toBeVisible()
  }
}

/** 断言客户详情 Tab 存在并可点击 */
export async function expectTabExists(page: Page, tabName: string): Promise<void> {
  const tab = page.locator(`.arco-tabs-tab:has-text("${tabName}")`)
  await expect(tab.first()).toBeVisible()
}

/** 点击客户详情 Tab */
export async function clickTab(page: Page, tabName: string): Promise<void> {
  const tab = page.locator(`.arco-tabs-tab:has-text("${tabName}")`)
  await tab.first().click()
  await page.waitForTimeout(500)
}

// ===================== 确认对话框操作 =====================

/** 确认 Arco Design 确认对话框 */
export async function confirmDialog(page: Page): Promise<void> {
  const popconfirmOk = page.locator('.arco-popconfirm .arco-btn-primary')
  if (await popconfirmOk.isVisible({ timeout: 3000 }).catch(() => false)) {
    await popconfirmOk.click()
    return
  }

  // 优先在可见的 Modal 中查找确认按钮
  const visibleModal = page.locator('.arco-modal:visible').last()
  const modalOk = visibleModal.locator('.arco-btn-primary, button:has-text("确定")')
  if (
    await modalOk
      .first()
      .isVisible({ timeout: 3000 })
      .catch(() => false)
  ) {
    await modalOk.first().click()
    return
  }

  throw new Error('未找到确认对话框')
}
