# Quality Guidelines

> Code standards, type safety, and forbidden patterns for the frontend.

---

## Pre-Development Checklist

Before writing frontend code, verify:

- [ ] Read a similar component in the same module to match patterns
- [ ] Use `<script setup lang="ts">` — never Options API
- [ ] Import API functions from `@/api/<module>` — never call axios directly
- [ ] Use `handleError()` from `@/utils/errorHandler` for all error handling
- [ ] Define TypeScript interfaces for all form data and component props
- [ ] Use Arco Design Vue components (`a-*` prefix) — do not mix UI libraries

---

## Tech Stack

| Tool | Version / Purpose |
|------|-------------------|
| Vue 3 | Composition API (`<script setup>`) |
| TypeScript | Type safety (strict mode) |
| Arco Design Vue | UI component library |
| Axios | HTTP client (with interceptors) |
| Vite | Build tool / dev server |
| pnpm | Package manager |

---

## API Layer

[来源: 项目源码 — `frontend/src/api/index.ts`]

The Axios instance is configured with:
- `baseURL: '/api/v1'`
- Request interceptor: attaches `Bearer` token from `localStorage` or `sessionStorage`（记住我 → localStorage；否则 sessionStorage）
- Response interceptor: checks `res.code !== 0` for business errors, auto-refreshes on 401

Per-module API files export typed functions:

[来源: 项目源码 — `frontend/src/api/customers.ts:4-39`]

```typescript
import api from './index'

export interface CustomerCreate {
  company_id: number
  name: string
  email?: string
  // ...
}

export function createCustomer(data: CustomerCreate) {
  return api.post('/customers', data)
}

export function getCustomers(params?: {
  page?: number
  page_size?: number
  keyword?: string
  // ...
}) {
  return api.get('/customers', { params })
}
```

### 响应解包契约（单层）

[来源: 2026-12-23 — 「结算单日志」页进页即 TypeError]

响应拦截器已 `return response.data`，业务代码拿到的就是 `{ code, message, data }`。
业务层只读**一层**：`res.data.list`，**禁止** `res.data.data.*`（多解一层得到 `undefined`，访问属性即 TypeError）。

```typescript
const res = await getInvoiceDetailLogs({ page: 1 })
rows.value = res.data?.list || []   // ✅
// rows.value = res.data.data.list  // ❌ Cannot read properties of undefined (reading 'list')
```

排查特征：页面一进入就弹错误、接口 200、控制台 `Cannot read properties of undefined (reading 'xxx')`——先数 `.data` 层数，并对照同一 API 已有调用点。

### API 函数必须声明单层泛型返回类型

[来源: 2026-12-23 — 字典接口（industryTypes/erpSystems/cooperationStatuses/managers）泛型写成 `{ data: X[] }`，导致每个消费者都写 `res.data?.data || res.data` 双兼容兜底]

```typescript
// ✅ 运行时 res.data 就是后端 data 字段（列表接口）
export function getErpSystemsList() {
  return api.get<ErpSystem[]>('/erp-systems')
}

// ❌ 多声明一层，类型系统反过来为双解包背书
export function getErpSystemsList() {
  return api.get<{ data: ErpSystem[] }>('/erp-systems')
}
```

- 列表接口泛型是数组元素类型（`IndustryType[]`）；分页接口是 `{ list, total, page?, page_size? }`。
- 禁止 `res.data?.data || res.data || []` 双结构兜底：它把契约错误变成静默兼容；泛型收紧后这类写法直接编译失败。
- 消费点直接读 `res.data`（列表）或 `res.data.list`（分页）；下拉 managers 统一 `res.data?.list || []`。
- 新增 API 函数一律带泛型；未带泛型的函数返回 `any`，是双解包复发的温床。

---

## Error Handling

[来源: 项目源码 — `frontend/src/utils/errorHandler.ts`]

The unified error handler maps backend error codes to categories and user-friendly messages:

```typescript
import { handleError } from '@/utils/errorHandler'

try {
  await createCustomer(data)
  Message.success('创建成功')
} catch (error: unknown) {
  handleError(error, '操作失败')
}
```

**Error categories** (matching backend `ErrorCodes`):

| Category | Code range | Example |
|----------|------------|---------|
| `CLIENT_ERROR` | 40000–40099 | Invalid params |
| `AUTH_ERROR` | 40100–40199 | Token expired |
| `FORBIDDEN_ERROR` | 40300–40399 | No permission |
| `NOT_FOUND_ERROR` | 40400–40499 | Resource missing |
| `SERVER_ERROR` | 50000+ | Internal error |

---

## Type Safety

- All form data must have a TypeScript interface defined
- Props must use `defineProps<{ ... }>()` with explicit types
- API response types should be defined in `@/types` and used in components
- Use `as const` for array literals in validation rules to satisfy type inference

---

## Forbidden Patterns

- ❌ **Options API** (`export default { data() { ... } }`) — use `<script setup lang="ts">`
- ❌ **Direct `axios.get/post` calls in components** — use `@/api/<module>` functions
- ❌ **`any` type** — define proper interfaces
- ❌ **`console.log` in production code** — remove before commit
- ❌ **Inline error handling** (`catch (e) { Message.error(e.message) }`) — use `handleError()`
- ❌ **Hardcoded API URLs** — the base URL is `/api/v1` (configured in `api/index.ts`)

---

## Visual Regression Baselines

> [来源: `frontend/tests/e2e/test_visual_regression.spec.ts`]

基线截图只校验**布局与结构**，不校验数据。数据驱动区域必须显式遮罩，否则基线会随造数波动而失败。

**What**: 通用遮罩 `getDynamicMaskSelectors()` 只覆盖 `.arco-table tbody`、`canvas` 等；若页面用原生 `<table>`（如余额管理 `.table-wrap`）、或数值来自接口（KPI 卡片），需在用例内追加遮罩。

**Why**: e2e-full 工作流并行跑全部用例，其它用例通过 API 造数会改变余额页的行数、KPI 数值与分页条数；未遮罩时同一份基线在不同运行间必然不一致。

**Example**（余额管理 A06）：

```typescript
mask: [
  ...getDynamicMaskSelectors(page),
  page.locator('.table-wrap tbody'),
  page.locator('.pagination'),
  page.locator('.kpi-value'),
  page.locator('.kpi-trend'),
]
```

**Related**: 遮罩内仍会比对卡片数量、标签文案、筛选器与表头，因此「新增/删除卡片、布局错位」这类回归依旧会被检出。更新基线须在**种子数据环境**（`scripts/seed.py --reset`）下执行 `npx playwright test test_visual_regression.spec.ts -g "A06" --update-snapshots`，不要用本地脏数据环境。

---

## Pre-commit: Trellis 任务文件提交陷阱

> [来源: 2026-10-22 会话 — `task.py archive` / `create` / `add_session.py` 的 auto-commit 连续失败]

**What**: `.trellis/scripts/` 下 `task.py` 与 `add_session.py` 生成的文本文件**不带文件末尾换行**，而 pre-commit 的 `end-of-file-fixer` 钩子（`.pre-commit-config.yaml:19`）会补上该换行。钩子修改文件后，pre-commit 的 stash 还原步骤与 auto-fix 冲突并回滚，表现为提交"成功"（hook 全 Passed）但 `git log` 中无新提交。

**受影响路径**（两次实际复现）：

| 触发脚本 | 被钩子修改的文件 | 场景 |
|---|---|---|
| `task.py archive` / `create` | `.trellis/tasks/<task>/task.json`、`prd.md` | 提交混入 `.trellis/` 变更时 |
| `add_session.py` | `.trellis/workspace/<dev>/index.md`、`journal-*.md` | 记录会话日志的 auto-commit |

**Why**: 该冲突对 `.trellis/` 与 `frontend/` 同时修改的提交几乎必然触发（前端文件本身合规，钩子只改 `.trellis/` 文件），且报错信息（`Stashed changes conflicted with hook auto-fixes... Rolling back fixes...`）不指向具体文件，容易被误判为代码问题而反复重试同一提交，形成"重写循环"。

**Example**：

```bash
# 现象：hook 全 Passed，但没有新 commit
python3 ./.trellis/scripts/task.py archive <task>
# [WARNING] Stashed changes conflicted with hook auto-fixes... Rolling back fixes...
# Archive moved on disk, but git auto-commit did not complete.

# add_session.py 的对应表现：
# [BLOCKED] Checkpoint: session N is recorded in journal-1.md and index.md,
#           but the auto-commit did not complete.

# 诊断：哪个文件被钩子改了（通常只有 1 行变更）
git status --porcelain   # MM <file> = 索引与工作区不一致
git diff --stat

# 修复：把钩子修复后的内容重新入索引，再提交（不要改文件内容）
git add .trellis/ && git commit -m "chore(trellis): 归档任务 ..."

# add_session.py 专属：直接重跑同一条命令，它自带 resume，
# 从 commit 步骤继续，不会重复记录 session
```

**Related**:

- 若提交内**只**含前端代码、`.trellis/` 文件未暂存则不触发；一旦 `.trellis/` 变更混入提交就会触发。
- 一次性规避：先 `printf '\n' >> <file>` 手动补换行再提交。
- 根治方案（未实施）：修改 `.trellis/scripts/` 中写文件的逻辑（`task.py` 与 `add_session.py`），统一以 `\n` 结尾生成 JSON/Markdown。
- 检测到"提交后 HEAD 未前进 + 钩子 auto-fix 冲突"时，按 `.omp/rules/stop-file-rewrite-loop-on-corruption.md` 的退出协议处理：停止自动修改、锁定已完成工作、向用户报告，不要重试同一提交路径。

---

## 聚合统计的空数据归零

消耗分析页 `Consumption.vue` 的 `calculateStats()`：`/consumption/trend` 返回空数组（筛选无结果）或仅 1 天时，
必须在函数开头把 `totalConsumption` / `totalOrderCount` / `dailyAverage` / 环比值归零，否则 KPI 卡片会残留上一次筛选的旧值
（表现为活跃客户数已变 0，而总消耗与平均客单价仍显示旧数据）。
派生指标（如平均客单价 = 总消耗 ÷ 订单总量）用 `computed` 推导，分母为 0 时返回 `null` 由模板显示 `-`，避免 NaN。

---

## 占比指标的分母口径

> [来源: 2026-12-21 — 消耗分析「活跃客户数」占比修复；见 `.trellis/spec/backend/analytics-consumption-filters.md`]

**What**: 占比/率类指标（如「活跃客户数」的 `占比 N%`）的分子与分母必须来自**同一筛选口径的完整数据源**。
分子分母不在前端拼凑：不允许用截断后的排行列表（如 `limit=500`）去重当分子，也不允许写死常数当分母
（旧实现 `Math.round(activeCustomers / 100 * 100)` 恒等于活跃数）。

**How**:

- 分母由后端计数查询返回（与分子共用筛选条件构建函数），前端只做 `round(active / total * 100)`；
- 分母为 0 时显示 `0%`（或按产品要求 `-`），不出现 `NaN`/`Infinity`；
- 后端响应新增字段时必须升级对应 cache_key 版本，避免旧缓存缺字段被前端回退成 0。

**基线 → 预期改进**：

- **基线**：`Consumption.vue` 的 `activeRate` 使用 `/ 100 * 100` 占位公式；活跃客户数从 `limit=500`
  的客户排行去重，>500 客户时被截断。
- **预期改进**：后续任何占比 KPI 先确认分母来源（后端同源统计），禁止前端魔数/截断数据推导；
  对照验证时检查新页面占比是否满足 `active_customers <= total_customers` 且 ≤100%。

---

## 路由：catch-all 404 与页面删除清单

[来源: 2026-12-23 — 删除「结算单日志」页后旧 URL 渲染空白]

**What**: 路由表必须有全局 catch-all，且挂在 `Layout` 的 children **末尾**：

```typescript
{ path: ':pathMatch(.*)*', name: 'NotFound', component: () => import('@/views/NotFound.vue') }
```

**Why**: 没有 catch-all 时任何未注册 URL（含已删除页面的旧链接）渲染空白布局，用户无任何反馈；
挂到某个子分组（如 `system`）的 children 里只会匹配该前缀，其余路径依旧空白。

删除一个页面时同步清理（缺一即残留）：

- [ ] 视图 `.vue` 文件
- [ ] `router/index.ts` 路由对象
- [ ] `constants/navigation.ts` 菜单项（AppSidebar / GlobalSearch 共用，自动消失）
- [ ] `constants/__tests__/navigation.test.ts` 中钉死该菜单的断言与子项数
- [ ] 旧 URL 由 catch-all 兜底为 404（无需重定向，除非要求保留书签）

## Dev Commands

```bash
cd frontend
pnpm dev          # Start dev server (localhost:5173)
pnpm build        # Production build
pnpm type-check   # TypeScript type checking
```
