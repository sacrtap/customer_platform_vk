# E2E Testing Guidelines

> Playwright E2E patterns for the Vue 3 + Arco Design SPA: isolation, timing,
> and the layout-parent-component trap.

## Scope / Trigger

- 触发：新增/改造 E2E 用例（`frontend/tests/e2e/**.spec.ts`）、排查 E2E 超时、
  引入会触发全屏遮罩的弹窗组件
- 适用于所有 Playwright 用例与会被其触达的前端组件

---

## 基本约定

- 用例文件位于 `frontend/tests/e2e/`；`playwright.config.ts` 硬编码
  `baseURL: 'http://localhost:5173'`，本地跑前需 `npx vite preview --port 5173`
- 登录态由 `global-setup.ts` 注入 `tests/e2e/.auth/admin.json`（storageState）；
  `fixtures.ts` 的 `authenticatedPage` fixture 自动复用它
- E2E 登录流程（`global-setup.ts` / `fixtures.ts` / `test-helpers.ts`）**必须勾选「记住我」**：
  未勾选时 token 落在 `sessionStorage`，而 Playwright `storageState` 只保存
  `localStorage` + cookie，复用时会全部变成未登录
- 改前端源码后必须 `npm run build` 重建 `dist`——`vite preview` 服务的是 `dist/`，
  不重建跑的是旧产物
- 跑前清 `rm -rf tests/e2e/.auth tests/e2e/test-results`，避免残留 storageState
  污染
- 用 `@smoke` 标签筛快速反馈：`npx playwright test --grep="@smoke"`

---

## 浏览器内 fixture 必须镜像真实数据契约

[来源: 2026-11-11 — VR 结算单号列宽回归。验收 fixture 手写 `VR202611-0001`
（13 字符），真实单号是 `VR-{YYYYMMDD}-{客户ID}-{4位随机码}`（22-24 字符），
fixture 与实现互相印证，测试「通过」但真实数据下溢出重叠]

本地 dev 库为空时用 `page.route` 补行是允许的，但 fixture 的**字段格式本身就是
被测对象的一部分**。fixture 与被测实现同源猜测时，验证会自洽地通过。

**规则**：

1. **字段值来自契约，不来自想象**：编号/拼接串查后端生成逻辑
   （`grep -rn "settlement_no\|invoice_no" backend/app/services/`）；日期时间查
   格式化函数（`formatDateTime` 含秒 → 19 字符）；金额查精度约定；枚举查
   `src/constants/`。
2. **取最长样例**，不是最短：单号取 `customer_id` 位数最多的一档，客户名取超长
   串（同时验证 ellipsis + tooltip），金额取带千分位与小数的最宽值。
3. **覆盖全状态矩阵**：按钮/标签随状态变化，每个状态的渲染宽度都要出现在
   fixture 里（本项目 VR 结算单 8 种状态）。
4. **断言用户可见结果**：几何边界（`right <= next.left`）、行数（按钮
   `top` 去重）、像素截图，而不是只断言「渲染了 N 行」。
5. **反向验证一次**：改回错误值跑测试必须失败。测试通过但不失败于旧实现，
   说明它没测到该行为（A24 用 `width: 150` 验证过会报 4 行重叠）。

---

## 布局父组件弹窗陷阱（关键）

`frontend/src/router/index.ts` 中 `/` 路由组件是 `Dashboard.vue`，`customers` /
`users` / `roles` / `billing/*` 等**全部**业务路由都是它的 **children**。因此
Dashboard 的 `onMounted` 副作用（如系统升级公告请求）在**每一个**需登录页面都会
触发。

Arco `a-modal`（`UpgradeAnnouncementModal` 等）通过 Teleport 挂到 `document.body`，
其 `mask-closable=false` 的全屏遮罩**不随路由切换销毁**，会拦截页面所有指针事件。
一旦该弹窗在目标页弹出，依赖点击的业务用例必然超时——这是 PR #75 E2E 全红的根因。

**推论**：任何在布局父组件（`/` → `Dashboard.vue`）`onMounted` 里发起的、可能
触发全屏遮罩弹窗的异步请求，都会污染所有 children 路由的 E2E。

---

## 抑制全屏遮罩弹窗：route 拦截为主，预写已读键为辅

> **基线问题**（2026-12-28 nightly Full E2E）：`test_responsive.spec.ts` 6 例
> （J03/J06/J15/J16/J17/J18）`locator.click` 60s 超时，日志显示
> `arco-modal-wrapper ... intercepts pointer events`。根因是仅靠
> `suppressUpgradeAnnouncement` 写已读键的**时序竞态**：登录后 Dashboard 挂载即请求
> `/api/v1/system/updates`，CI/本地后端 + Redis 缓存命中时几毫秒返回，早于
> `waitForURL` 之后的 `page.evaluate` 写键，弹窗已经弹出。
> **预期改进**：自行登录的空 storageState 用例一律在导航前 `stubSystemUpdates(page)`
> 拦截公告接口（无时序竞态）；预写键仅作为 storageState 场景的辅助。

### 主防线：拦截公告接口返回空列表

```ts
// frontend/tests/e2e/test-helpers.ts
export async function stubSystemUpdates(page: Page): Promise<void> {
  await page.route('**/api/v1/system/updates', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ code: 0, message: 'success', data: { updates: [] } }),
    })
  )
}
```

- **必须在页面导航前调用**（`page.route` 只对后续请求生效）：在
  `context.newPage()` 之后、`page.goto('/login')` 之前
- 接口返回 `updates: []` → Dashboard 判定 `updates.length === 0` 直接返回，不弹窗
- 不依赖任何时序，也不受后端 GitHub 请求快慢/缓存命中影响

### 辅助：预写已读键

在登录后立即预写公告的「已读」localStorage 键（按组件的「用户 × 浏览器」口径），
取一个远未来的 ISO UTC 串：

```ts
// frontend/tests/e2e/test-helpers.ts
export async function suppressUpgradeAnnouncement(page: Page): Promise<void> {
  await page.evaluate(() => {
    const raw = localStorage.getItem('user_info')
    /* ...解析 uid... */
    localStorage.setItem(`upgrade_announcement_last_read_${uid}`, '9999-12-31T23:59:59Z')
  })
}
```

`9999-12-31T23:59:59Z` 词法上必然 ≥ 任何真实部署时间，使组件的
`latest > lastRead` 判定为 false → 不弹。复用 `global-setup.ts` storageState 的
用例依赖其预写的键即可。

**注意**：弹窗出现后写键**无法关闭**当前弹窗（Arco modal 的 visible 由组件状态
控制，不监听 localStorage 变化），所以预写键只有在请求返回前写才有效——这正是
CI 上竞态失败的原因，故不能作为唯一防线。

### 何不用「等弹窗出现再点关闭」

- 有时序窗口：`beforeEach` 里 `goto('/')` 后接口常未返回，`beforeEach` 已结束，漏点
- 弹窗已出现时写键也不关闭当前弹窗（见上）
- 慢且不可靠

---

## 自建 context 的用例需自行拦截公告

`test_responsive.spec.ts` 等用 `browser.newContext({ storageState: { cookies: [],
origins: [] } })` 自建 context 登录，**不吃** global-setup 的 storageState，故必须
在**每个登录点**的 `context.newPage()` 后立即 `await stubSystemUpdates(page)`。
`fixtures.ts` 的 `authenticatedPage` 与 `uiLogin` 的回退登录分支也已注册该拦截；
复用 storageState 的主路径从 `global-setup.ts` 预写的键直接受益，无需逐用例处理。

---

## networkidle 与出站请求

`waitForLoadState('networkidle')` 要求 500ms 内无网络活动。当布局父组件的
`onMounted` 发起慢出站请求（如 GitHub 匿名请求 3-4s）时，`networkidle` 会被反复
打断。base 版（无该请求）能秒级达成，引入慢请求后可能拖到数十秒甚至超时。

规避：要么在 `onMounted` 里把非首屏请求延迟到 `window` `load` 事件之后
（见 `Dashboard.vue` 公告段），要么用例侧改用 `waitForSelector('.side')` 等具体
元素等待，不依赖全网络静默。

---

## 文本选择器劫持：`has-text` 是子串匹配，`.first()` 会命中侧边栏

`button:has-text("编辑")` 是**子串**匹配：任何按钮文本含「编辑」二字都会命中。
侧边栏导航按钮（如「VR编辑费用结算」）在 DOM 中位于主内容**之前**，`.first()`
解析到的会是导航按钮而非页面主按钮——表现为 `toBeVisible` 失败（侧边栏按钮
`display:none`/`v-show=false`）或断言对象错误。这是 PR #111 首次暴露的问题：
新增侧边栏菜单项后，3 个客户测试文件共 5 处 `button:has-text("编辑")` 调用被劫持。

**规则**：业务断言的选择器必须限定主内容区根节点（本项目为 `.page`），排除
侧边栏/导航：`page.locator('.page button:has-text("编辑")')`。新增任何含既有
按钮文本作子串的菜单项/按钮时，全局排查 `has-text` 选择器的 `.first()` 调用点。

---

## 视觉回归基线：`maxDiffPixelRatio` 容差与「该不该更新基线」的判定

`test_visual_regression.spec.ts` 的截图选项含 `maxDiffPixelRatio: 0.1`
（10% 像素容差）。`--update-snapshots` 的行为：**仅当对比失败（差异超阈值）时
才重写基线**；差异在容差内判定通过、不重写。由此：

- **小 UI 增量（如侧边栏新增一个菜单项）不会导致基线更新，也不会导致测试
  失败**——整页差异通常 <10%（实测新增一个子菜单项致 /invoices 页差异 6.15%），
  被容差吸收。不要因为「加了菜单项」就重建全部基线。
- 基线失败先做**归因**：在**功能前提交**上 `git checkout <pre-feature> -- src/`
  → `npm run build` → 重跑视觉套件。若同样失败 → 既有失败（多为 dev 库数据
  漂移：KPI 卡数值、表格行数、页高变化），与本改动无关，保持基线不动；把
  dev 库数据烧进共享基线反而会让 CI 视觉任务（不同种子数据）失败。
- 用 PIL 量化定位：`ImageChops.difference` 对比旧基线与新渲染的差异像素占比，
  与 0.1 比较即可预判基线是否需要更新。

---

## 组件库 DOM 契约漂移：表格重构后全量与 smoke 的盲区

[来源: 2026-11-18 — 定时 Full E2E 自 11-01 起连续 3 次红在同 5 个用例（PR #131）]

**症状**：PR Checks 全绿，但每周定时 `Full E2E Suite` 稳定失败：
`test_customer_batch_edit` 4 条 `locator.click: Test timeout of 60000ms exceeded`
（`element is not visible`），`test_customer_management` › 分页功能
`locator.textContent: Timeout 15000ms exceeded`。

**根因**：#84「统一列表表格组件」（`5b5ea9c`，10-27）把客户列表从自建
`src/components/ui/Pagination.vue` 迁到 Arco `a-table` 内建选择列与分页，spec 仍在断言旧 DOM：

- 行勾选点 `input.arco-checkbox-target`：Arco 把它压成
  `width/height: 0; opacity: 0`（`@arco-design/web-vue/es/checkbox/style/index.css`），
  Playwright 判定 not visible → 点击永远超时。
- 分页查 `.page-btn.active` / `.page-size-select`：这两个类只存在于自建
  `Pagination.vue`；Arco 内建分页是 `.arco-pagination-item-active` /
  `.arco-pagination-options`。

**规则**：

1. 操作 Arco 复选框一律点可见的 `label.arco-checkbox`（helper：
   `clickRowCheckbox()`，见 `tests/e2e/test-helpers.ts`）；读取勾选状态可继续用内部
   `input[type="checkbox"]` 的 `isChecked()`（不需要可见性）。
2. 分页/表格断言必须对应「当前实际渲染的组件」：
   - Arco 内建分页：`.arco-pagination-item-active` / `.arco-pagination-options`
   - 自建分页：`.page-btn.active` / `.page-size-select`
3. 替换或统一列表组件时，先全仓排查 spec 的 DOM 假设：
   `rg "input\[type=\"?checkbox|\.page-btn|page-size-select|table-section" tests/e2e`
4. 文本等待用 `await expect(locator).toHaveText(...)`（自带重试），不要
   `textContent()` + `waitForTimeout` 拼时序。

**为什么漏过 PR 门禁**：这两个文件不在 `@smoke` 子集，扩展集只由定时 Full E2E 覆盖。
改动列表页 DOM 结构后，应手动对分支触发一次全量任务：
`gh workflow run e2e-full.yml --ref <branch>`（约 9 分钟），否则漂移要等到下个周日才暴露。

---

## 顶栏组件重构后选择器漂移：`@smoke` 子集的系统性盲区

[来源: 2026-12-07 — 定时 Full E2E #47726071165 红 8 例，全部找不到搜索框]

**症状**：PR Checks 全绿，每周定时 `Full E2E Suite` 稳定失败 8 例：
`test_accessibility` K04/K07/K08、`test_layout_shell` C12/C13/C14、
`test_design_tokens` B06、`test_responsive` J12，报
`locator('.search'): element(s) not found`。

**根因**：`232a0c9 feat(search): 全局搜索支持模块与客户跳转`（12-02）重写了顶栏
搜索组件，DOM 契约整体改变，E2E 选择器一处未同步：

| 断言目标 | 重构前 | 重构后 |
|---|---|---|
| 搜索容器（role/aria-label） | `.search` | `.global-search` |
| 输入框 | `.search input` | `.global-search input` |
| 14px 圆角 | `.search` 自身 | `.search-box` |
| ≤640px 换行全宽 | `.search` | `.header-search`（AppHeader 传入） |
| Enter 行为 | 弹 Arco message | 选中首个结果 `router.push` |

这 4 个 spec 均无 `@smoke` 标签，而 PR Checks 的 E2E job 只跑
`--grep="@smoke"`；全量只在每周定时任务执行——漂移引入后最长一周才暴露。

**规则**：

1. 顶栏搜索选择器统一从 `frontend/tests/e2e/test-helpers.ts` 的
   `GLOBAL_SEARCH_SELECTORS` 导入（`container` / `input` / `box` / `panel` /
   `header`）；组件类名变化时只改这一处常量，spec 不重复硬编码。
2. 选择器优先锚定**语义属性**（`[role="search"]`、`[aria-label="全局搜索"]`），
   样式类名只用于样式断言。语义属性不随类名重构漂移。
3. 组件重构 PR 若触及布局/顶栏/全局搜索，本地至少跑受影响的 spec 文件：
   `npx playwright test tests/e2e/test_accessibility.spec.ts tests/e2e/test_layout_shell.spec.ts --project=chromium`；
   或 `gh workflow run e2e-full.yml --ref <branch>` 手动跑全量。
4. 交互断言对准当前实现结果（面板可见、URL 变化），不要沿用已删除的提示
   （message）语义。
5. 「顶栏无障碍」组已标记 `@smoke`（K04 容器 role/aria-label + K05 SVG
   aria-hidden）：容器契约类漂移在 PR 门禁即暴露，不必再等每周全量。
   新增关键布局契约断言时，优先放进该 `@smoke` 组，而非另开不带标签的 spec。

---

## See Also

- [Component Guidelines](./component-guidelines.md) — Arco modal Teleport 行为、
  visible 父组件持有约定
- [Quality Guidelines](./quality-guidelines.md) — lint/type-check 命令、pre-commit
  陷阱
