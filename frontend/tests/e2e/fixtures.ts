import { test as base, expect, type Page } from '@playwright/test'
import { suppressUpgradeAnnouncement, stubSystemUpdates } from './test-helpers'

/**
 * Playwright 测试夹具
 *
 * 提供预配置的测试页面和认证状态
 */

// 扩展测试夹具
export const test = base.extend<{
  loginPage: Page
  authenticatedPage: Page
}>({
  loginPage: async ({ page }, use) => {
    // 导航到登录页，使用 domcontentloaded 减少等待时间
    await page.goto('/login', { waitUntil: 'domcontentloaded', timeout: 30000 })
    // 等待登录表单加载
    await page.waitForSelector('input[field="username"], input[type="text"]', { timeout: 10000 })
    await use(page)
  },

  authenticatedPage: async ({ page }, use) => {
    // 快速路径：global-setup 已通过 storageState 注入登录态（18 个文件依赖本 fixture，
    // 每用例原先要花 2-3 秒重新登录）。
    // 用 localStorage 的 token 判断而非 URL：goto('/') 的重定向是异步的，URL 判断会误跳过登录。
    await page.goto('/', { waitUntil: 'domcontentloaded', timeout: 30000 })
    const hasToken = await page.evaluate(() => Boolean(localStorage.getItem('access_token')))

    if (!hasToken) {
      // 回退路径：storageState 缺失或失效时执行完整登录
      // 先拦截公告接口：登录后 Dashboard 挂载即请求，写已读键的时序在 CI 上会输给接口返回
      await stubSystemUpdates(page)
      await page.goto('/login', { waitUntil: 'domcontentloaded', timeout: 30000 })
      await page.waitForSelector('input[field="username"], input[type="text"]')
      // Arco Design 输入框使用 field 属性而不是 name
      await page.fill('input[field="username"], input[type="text"]', 'admin')
      await page.fill('input[field="password"], input[type="password"]', 'admin123')
      // 勾选「记住我」：勾选后 token 才写入 localStorage，storageState 才能保存并复用登录态
      await page.locator('label.arco-checkbox', { hasText: '记住我' }).click()
      await page.click('button[type="submit"], button:has-text("登录")')
      // 增加超时时间到 60s，等待登录成功跳转
      await page.waitForURL('/', { timeout: 60000, waitUntil: 'domcontentloaded' })
      // 额外等待确保页面完全加载
      await page.waitForTimeout(1000)
    }

    // 系统升级公告弹窗带全屏遮罩（mask-closable=false），不关闭会拦截后续所有点击
    await suppressUpgradeAnnouncement(page)

    // 等待应用外壳渲染完成（替代原先登录后的固定 1s 等待，更快且更稳）
    await page
      .waitForSelector('nav[role="navigation"], header, .arco-layout', { timeout: 15000 })
      .catch(() => {})
    await use(page)
  },
})

export { expect }
