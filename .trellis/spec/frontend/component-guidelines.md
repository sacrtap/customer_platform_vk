# 组件规范（Vue 3 + Arco Design）

> `frontend/src/views/**`、`frontend/src/components/**` 的组件编写契约与实战陷阱。

## Scope / Trigger

- 触发：新增/改造页面组件、弹窗组件，或调整按钮权限门控
- 适用于所有 `.vue` 单文件组件

---

## 基本约定

- 一律 `<script setup lang="ts">`；props 用 `defineProps<{...}>()`（类型字面量，不用运行时对象写法）
- emits 用 `defineEmits<{ 'update:visible': [value: boolean]; success: [] }>()` 类型化写法
- 不使用 `any`（见 [Type Safety](./type-safety.md)）；数据访问走 `@/api/<module>`，不直接调 axios
- 弹窗出现/关闭状态由父组件持有：子组件 `visible` prop + `update:visible` emit（`computed` 双向桥接）

---

## Modal 表单模式（项目既有约定）

```vue
<a-modal
  v-model:visible="isVisible"
  :title="title"
  :ok-text="loading ? '导入中...' : '开始导入'"
  :confirm-loading="loading"
  @before-ok="handleSubmit"
  @cancel="emit('update:visible', false)"
>
```

- `@before-ok` 返回 `false` 可阻止弹窗关闭（校验失败/存在错误行时保持打开，便于用户查看错误明细）
- 提交按钮的 loading 文案通过 `:ok-text` 切换，不用额外 loading 组件

---

## 导入弹窗契约（`views/billing/components/ImportModal.vue`）

通用导入弹窗，四个 billing 页面复用。

| prop | 类型 | 说明 |
|---|---|---|
| `visible` | `boolean` | 弹窗可见性（父组件持有） |
| `title` | `string` | 标题，如「批量导入计费规则」 |
| `importApi` | `(file: File) => Promise<{ data: ImportResult }>` | 导入接口 |
| `templateApi` | `() => Promise<{ data: Blob }>` | 模板下载接口 |
| `templateFileName` | `string` | 下载保存的模板文件名 |

| emit | 说明 |
|---|---|
| `update:visible` | 可见性变更 |
| `success` | **至少一条导入成功**时触发，父组件据此刷新列表 |

```ts
interface ImportResult {
  success_count: number
  error_count: number
  errors?: string[]
}
```

### 关键行为

- 文件校验：`f.type.includes('spreadsheetml') || f.name.endsWith('.xlsx')`，大小 ≤ 20MB
- 结果区按 `error_count === 0` 切换 success/warning 提示，并列出 `errors`
- **`emit('success')` 的条件必须是 `success_count > 0`（不是 `error_count === 0`）**：部分成功的场景下若依赖 `error_count === 0`，父列表不会刷新，用户看不到刚导入成功的数据

---

## 页面按钮样式统一契约（渲染值以 design.md 3.3.1 为准）

> **基线问题**（2026-12-28）：运营工作台「刷新数据」用 `a-button type="primary"`（渐变主按钮），其余页面刷新按钮是白底次按钮；且全站页面按钮存在两套渲染——`a-button`（32px / `padding 0 15px` / `font-weight 400`）与手抄 `.btn`（36px / `padding 9px 12px` / `font-weight 700`），主按钮 `.btn.primary` 纯色 vs `a-button primary` 渐变；表格内自定义 `.btn` 小按钮（`4px 6px` / 12px 圆角 / 700）与 `.arco-table .arco-btn-size-small` 覆盖（`4px 10px` / 8px 圆角 / 600）也不一致。
> **预期改进**：新增/修改页面按钮按下列值实现，改动用 `getComputedStyle` 结构化对比验证（见 skill `frontend-visual-parity-verify`）。

| 场景 | 尺寸 / 字重 / 圆角 | 颜色 |
|---|---|---|
| 常规主按钮 | `height 36px; padding 9px 12px; font-weight 700; radius 12px` | `linear-gradient(135deg, #1d4ed8, #2563eb)` + `box-shadow 0 8px 20px rgba(29,78,216,.25)`（hover 渐变反向 + `translateY(-1px)` + `0 12px 28px`） |
| 常规次按钮 | 同上 | 白底 + `1px solid var(--line)`，hover `#93c5fd / #eff6ff` |
| 表格操作列小按钮 | `padding 4px 10px; font-size 12px; font-weight 600; radius 8px` | 白底（danger 红字浅红框） |

- **实现首选 Arco `a-button`**：主 `type="primary"`，次默认；`arco-theme.css` 的 `.arco-btn-size-medium` 已把常规按钮统一到上表（36px / 9px 12px / 700），主按钮渐变由 `.arco-btn-primary` 全局提供
- 历史页面的 scoped `.btn` / `.btn.primary` 必须与上表**同值**：只改 `a-button` 或只改 `.btn` 会立刻回到两套渲染
- **语义约束**：页面级「刷新」类重复操作一律用**次按钮**（白底），不要用 `type="primary"`；主按钮只留给「新建 / 创建 / 同步」等推进动作
- 表格内小按钮：DataTable 的 `size="small"` 由 `.arco-table .arco-btn-size-small` 全局覆盖；自定义 `.btn` 表格（`CustomerTable` / `BalanceTable` / billing 列表页操作列）须在页面内显式对齐上表，内联 `padding: 4px 10px; font-size: 12px` 不能替代（圆角与字重仍会漂移）
- 已知未收敛项（改动前先确认是否属本任务）：`PricingRuleModal` 的 `.btn`（`6px 14px` / 6px 圆角 / 500）、`BatchToolbar` 的 `.btn`（`6px 12px` / 12px 字）、表格内 `.btn-primary-sm` 主色小按钮与「表格操作列统一白底」规范的差异

---

## 按钮权限门控

```vue
<button v-if="can('billing:pricing_import')" class="btn" @click="importVisible = true">导入规则</button>
<button v-if="can('billing:pricing_export')" class="btn" @click="handleExport">导出</button>
```

- `can()` 来源于 `useAppLayout()` / 页面 composable，内部调用 `userStore.hasPermission(code)`
- 新增权限码须同步后端 `@require_permission`、`seed.py`、`conftest.py`（见 [后端导入导出规范](../backend/import-export.md) 的权限码变更检查清单）

> **Warning（验证陷阱）**：`userStore.hasPermission` 对 `roles` 含「超级管理员」的用户**无条件返回 `true`**。
> 用管理员账号验证"按钮是否按权限显隐"永远会通过。验证权限门控必须构造**非超管身份**
> （如把 `user_info.roles` 改为业务角色 + 只写入部分权限码的 `user_permissions`）后再观察按钮。

### 同一操作的多入口必须同门控（列表行内 vs 详情抽屉）

**基线问题**（2026-11-05，PR #117 review 发现）：`Invoices.vue` 列表行内的「提交」「取消」「客户确认」「重试扣款」4 个按钮**从未有过 `can()` 门控**（仅状态判断），而详情抽屉 `InvoiceDetailDrawer.vue` 的同名操作一直有门控——同一操作两个入口，一个拦一个不拦。无权限用户点列表按钮走到后端才 403，体验上「按钮可见但点击失败」。

**根因（变更方法论盲区）**：权限码切换/整改时用 `grep 'billing:edit'` 之类**以旧码为锚点**定位切换点，天然漏掉「历史上就没有 can() 的按钮」——它们不匹配任何旧码 grep。正确锚点是**操作**：列出页面全部操作按钮 → 对每个按钮核对「后端端点权限码 ↔ 前端 can()」双向存在。

**预期改进（操作按钮审计表）**：改造任一页面按钮权限时，先在 spec/任务文档落一张表再动手：

| 按钮 | 所在入口 | 后端端点 | 后端码 | 前端 can() |
|---|---|---|---|---|
| 提交 | 列表行内 + 抽屉 + 批量工具栏 | submit/batch-submit | `billing:invoice_submit` | 三处都要有 |

多入口（列表行内/详情抽屉/批量工具栏/页头）必须逐格打勾，不允许「抽屉有了就行」——本案例中抽屉全对、行内全无，就是逐格核对抗住的典型。

**验证方式**：非超管身份下对同一状态记录各入口按钮集（DOM 级），与超管身份对比——权限差即按钮差，两者有一处相同即为漏门控。

---

## 页面级异步按钮契约（导出/同步类请求）

导出、同步等**同步阻塞型**请求必须给按钮加「进行中」状态。缺了它，用户会重复点击触发多次请求。

### 首选：`useExportAction` composable

导出类动作（调 `exportXxx` 拿 Blob 再触发下载）**一律用 `useExportAction`**，不要手抄状态与下载代码：

```ts
import { useExportAction } from '@/composables/useExportAction'

const { exporting, run: runExport } = useExportAction({
  exportApi: exportBalances,
  // 传函数以依赖当前筛选条件；传字符串则固定
  filename: () => `balances_${new Date().toISOString().slice(0, 10)}.xlsx`,
  // 有自定义提示时置为 false，改由 onSuccess 接管
  successMessage: false,
  onSuccess: (res) => {
    if (res.headers?.['x-truncated'] === 'true') {
      Message.warning('数据超过 5 万条，仅导出了前 5 万条，请缩小筛选范围后再导出')
    } else {
      Message.success('导出成功')
    }
  },
})

const handleExport = () => runExport(buildExportParams())
```

该 composable 已统一处理：`exporting` 状态与 `try/finally` 复位、Blob 构造、`<a download>` 点击、**延迟 1s 回收 object URL**（Safari/Firefox 会在下载启动前撤销导致失败）、`handleError` 兜底。

| 选项 | 说明 |
|---|---|
| `exportApi` | 导出接口，参数由 `run()` 传入 |
| `filename` | 字符串或函数（函数可读取当前筛选条件） |
| `successMessage` | 默认 `'导出成功'`；`false` 表示不提示（交给 `onSuccess`） |
| `onSuccess(res)` | 收到原始响应，可读 `X-Truncated` 等响应头 |
| `errorMessage` | 失败兜底文案，默认 `'导出失败'` |

### 非导出类异步动作：手写状态

批量提交/删除、下载明细、重新生成等非导出动作用不到 `useExportAction`，按既有范式手写：

```ts
const batchLoading = ref(false)
const onBatchDelete = () => {
  Modal.confirm({
    title: '确认批量删除',
    onOk: async () => {
      batchLoading.value = true
      try {
        await doBatchDelete()
      } catch {
        // 错误消息已由上层处理
      } finally {
        batchLoading.value = false
      }
    },
  })
}
```

```vue
<!-- 页面按钮：禁用 + 文案切换，二者缺一不可 -->
<button class="btn" :disabled="batchLoading" @click="onBatchDelete">批量删除</button>
```

| 要点 | 说明 |
|---|---|
| `finally` 复位 | 只写 try 分支的话，请求失败后按钮会**永久卡在「进行中」** |
| 状态放 composable | 页面级按钮与批量工具栏可能共用同一 handler，状态须从 composable 暴露，两边才能同步 |
| 批量入口同步禁用 | 同一 action 的第二个入口（如批量工具栏的「批量导出」）必须同步 `:disabled`，否则绕过防护 |
| 仅禁自身按钮 | 禁用范围限于触发该 action 的按钮，不要连带禁用页面其他操作（如「刷新」） |
| 共享 loading 的取舍 | 一组互斥的批量按钮可共用一个 `batchLoading`（任一进行中即全禁），避免用户中途切换动作 |

### ESLint 护栏：`local/async-button-loading`

`eslint-rules/async-button-loading.js` 会检查 `<button @click="handleXxx">` 是否绑定了 `:disabled` / `disabled` / `:loading`，命中即报错（CI 阻断）。

- 判据：`@click` 为裸标识符或 `identifier(...)` 调用，且标识符匹配 `^(handle\|on\|run\|do)[A-Z]`
- 白名单 `SYNC_HANDLERS`：确属同步的 handler（打开弹窗、分页、纯前端提示）加进去即可豁免
- **不要把规则关掉了事**——它是这类 bug 的静态防线

> **Warning（一致性陷阱）**：本契约曾被 5 个页面手抄，其中 2 个抄漏（客户管理页、结算单页），
> 另有 9 处其他异步按钮从未实现。新增异步按钮前先跑 `npx eslint .`，确认不触发
> `local/async-button-loading` 再提交。

---

## 常见陷阱

| 现象 | 原因 | 处理 |
|---|---|---|
| 页面白屏，`#app` 只剩 `<!---->`，无 console 报错 | 访问了未定义的路由路径（如 `/billing/balance`，实际路由是 `/billing/balances`），`router-view` 渲染空注释节点 | 核对 `router/index.ts` 的实际 `path`；路径错误不会产生 JS 错误 |
| 断言"弹窗未打开"却读到别的弹窗内容 | 页面 DOM 中同时存在多个 `.arco-modal`（历史弹窗未卸载） | 按可见性过滤：`Array.from(document.querySelectorAll('.arco-modal')).find(x => x.offsetParent !== null)` |
| 导出失败时提示英文 `Bad Request` 而非后端文案 | axios 拦截器错误分支未解析 Blob 错误体 | **已修复**：`api/index.ts` 错误分支对 `Blob` 先 `await data.text()` 再 `JSON.parse`。新增下载链路无需额外处理，但**不要**在拦截器外重复解析 Blob |
| 单测挂载含 `a-modal` 的组件：`wrapper.find('textarea')` 找不到，`attachTo: document.body` 后仍不稳定 | `a-modal` 内容 Teleport 到 body，不在 VTU 组件树内；且真实 modal 打开依赖 rAF，jsdom 下时序不稳 | stub `a-modal` 并透传交互事件（`@before-ok`/`@cancel`）与 `title`，弹窗主体（表单/校验）保持真实组件：`{ props: ['title'], template: '<div><slot /><button @click="$emit(\'before-ok\')">确定</button></div>' }`；参照 `components/__tests__/RollbackModal.test.ts` |
| `a-progress` 显示 `8550%`、进度条宽度溢出 | Arco 2.57 的 line progress 把 `percent` 当 **0-1 比例**（`es/progress/line.js` 内部 `percent * 100`），传 0-100 会被放大百倍；`status="active"` 也不是合法值 | 传 0-1：本地状态是 0-100 时绑定处 `/100`；后端 `SyncTask.percentage`、`completed_days/total_days` 已是 0-1，**直接传**。`status` 只用 `normal/success/danger/warning`。2026-12-21 已修 `Forecast.vue` / `ProgressView.vue` / `SyncLogs.vue`；`BatchDownloadDetailModal` 的 computed 本就是 0-1（勿「顺手」乘 100） |


---

## 受控显示文本组件：清空显示需重建实例

**现象**：父组件把 `v-model` 绑定的值置为 `undefined` 后，子组件输入框里**仍显示上一次选中的文本**（数据层已清空，视图层没清）。

**原因**：`CustomerAutoComplete` 这类组件把显示文本存在**组件内部 ref**（`displayText`），
模板绑的是 `:model-value="displayText"` 而不是 `props.modelValue`：

```vue
<!-- 子组件内部：显示文本与 modelValue 解耦 -->
<a-auto-complete :model-value="displayText" @select="handleSelect" @input="handleInput" />
```

组件只在自己交互（`handleSelect` / `handleClear` / `handleInput`）或 `displayName` prop 变化时更新它。
父组件**单向**改 `modelValue`（尤其置 `undefined`）不会回写显示文本。

**处理**（在不改动通用组件本身的前提下）：父组件用 `:key` 重建该实例。

```vue
<!-- 父组件：每次弹窗打开递增 key，强制重建 → displayText 归零 -->
<CustomerAutoComplete :key="customerPickerKey" v-model="form.customer_id" />
```

```ts
const customerPickerKey = ref(0)

watch(
  () => props.visible,
  (val) => {
    if (val) {
      customerPickerKey.value += 1 // 先重建组件，再清数据模型
      form.customer_id = undefined
    }
  }
)
```

> **验证陷阱**：`watch(() => form.customer_id)` **在值未变化时不触发**（例如重新选中同一个客户）。
> 因此「重选同一客户」不能用来验证刷新逻辑 —— 必须做真实变更（改周期、换客户）。

---

## 布尔筛选项：FilterDropdown 的 string ↔ boolean 桥接

[来源: 2026-09-20 — 客户列表新增 是否结算/是否重点客户/是否房产客户/是否停用 四个布尔筛选]

`FilterDropdown.vue` 的 `modelValue` 类型是 `string | string[]`，options 的 value 也是 string
（「全部」用空串 `''` 表示）。**布尔字段不能直接 `v-model`**，需在 `CustomerFilters.vue` 内做
string ↔ boolean | null 转换，遵循现有 `managerValue` computed 模式：

```vue
<FilterDropdown v-model="settlementEnabledValue" label="是否结算"
  :options="BOOLEAN_FILTER_OPTIONS" @apply="handleSearch" />
```

```ts
// BOOLEAN_FILTER_OPTIONS 定义在 constants/customerOptions.ts
// [{ label: '是', value: 'true' }, { label: '否', value: 'false' }]

const settlementEnabledValue = computed({
  get: () => (filters.value.is_settlement_enabled === null ? '' : String(filters.value.is_settlement_enabled)),
  set: (val: string) => { filters.value.is_settlement_enabled = val === '' ? null : val === 'true' },
})
// keyCustomerValue / realEstateValue / disabledValue 同理
```

**约定**：
- filters 模型字段类型 `boolean | null`，`null` = 全部（不筛选）。
- 新增布尔筛选项 = 4 处同步：`Filters` 接口 + `createDefaultFilters` 默认值 +
  `buildParams` 传参（`if (x !== null) params.x = x`）+ `CustomerFilters.vue` 下拉与 computed。
- 共享选项常量 `BOOLEAN_FILTER_OPTIONS`（是/否，string value）放 `constants/customerOptions.ts`，
  不要在各页面重复定义。

> **Warning**: FilterDropdown 的「全部」选中时 emit `''`，必须映射回 `null`（不是 `false`），
> 否则「全部」会变成筛选「否」。

---

## a-spin 加载态居中：根元素撑满 + AND 组合选择器

[来源: 2026-09-20 — `EditCustomerDialog.vue` loading 图标偏上/偏左修复]

**现象**：`<a-spin :loading="fetchLoading">` 包裹暂不显示的表单（内容 `v-show` 隐藏）时，
loading 图标不在弹窗内居中——因为 a-spin 根元素高度塌陷。

**根因**：Arco 的 `.arco-spin-loading .arco-spin-mask-icon` 已经用
`top:50%; left:50%; transform:translate(-50%,-50%)` 定位图标；但容器（modal body）塌陷
（内容隐藏 → 高度/宽度为 0），50% 参照就是 0，图标偏到一角。

**修复**（关键两点）：

```vue
<a-spin :loading="fetchLoading" class="edit-dialog-spin">
```

```css
/* 根元素在 loading 时自身带 .arco-spin-loading class（Arco 加在根节点上） */
.edit-dialog-spin.arco-spin-loading {
  display: block;
  width: 100%;
  height: 100%;
  box-sizing: border-box;
}
```

1. **要用 AND 组合选择器 `.edit-dialog-spin.arco-spin-loading`，不是 `:deep(.arco-spin)`**：
   `<a-spin>` 渲染的根元素 **自身**就是 `.arco-spin`（class 合并到同一节点），
   `:deep(.arco-spin)` 后代选择器匹配不到自己 → 样式不生效。
   同样不能选 `.edit-dialog-spin :deep(.arco-spin)`（它要求 `.arco-spin` 是后代）。
2. **用 `height:100%` 对齐 modal body 的 content-box，不要用 `min-height` 硬编码**：
   body `height:600px` + padding 24px 上下 → content 552px；`height:100%` 精确填满内容区，
   mask-icon `top:50%` 即为可视区正中。用 `min-height:600px` 会因 padding 叠加溢出，
   图标仍偏下（dy≈24px）。

> **验证陷阱**：本地 API 很快，加载态一闪而过，浏览器截图往往来不及 —— 用 XHR/fetch
> 拦截延迟响应制造加载窗口再量 `getBoundingClientRect()` 与 body/内容区中心对比；
> 断言 `dy<2px` 且图标中心 ≈ 内容区中心。模态容器 padding 左右可能不对称
> （`paddingRight` 被 body-style 覆盖过），水平对比应参照内容区中心而非 border-box 中心。

## 标签类样式不得按颜色变体单独加 margin（列内左对齐）

[来源: 2026-10-28 — 客户列表「结算方式」列标签未左对齐]

**现象**：客户列表「结算方式」列，预付费（`.tag.green`）标签紧贴单元格左缘，
后付费（`.tag.blue`）标签却向右偏移 6px，两行不对齐。

**根因**：`.tag.blue` 规则里单独写了 `margin-left: 6px`，而 `.tag.green`/
`.tag.amber`/`.tag.red`/`.tag.gray` 都没有——同一组「标签」的视觉变体
（颜色类）被赋予了**不对称的外边距**。这条 `margin-left` 原是为「行业单元格」
里行业名与「重点」蓝标签之间隔而加，但该单元格已用 flex `gap: 6px` 控制间距，
且 `.industry-cell .tag { margin-left: 0 }` 覆盖了它——所以行业单元格内实际不生效，
真正受影响的只有行业单元格**之外**、直接渲染在单元格里的蓝标签（即结算方式列）。

**修复**：删除 `.tag.blue` 上的 `margin-left: 6px`（颜色变体只管配色，不管定位）。
元素间间距一律交给**布局容器**（flex `gap` / grid `gap`）或**局部规则**
（`.industry-cell .tag`），不要写在全局颜色类上。

**规则**：
- 颜色变体类（`.tag.blue/green/...`）只承载 `background`/`color`，**不承载
  `margin`/`padding`/`position` 等布局属性**——否则同一 `.tag` 在不同列里
  因为颜色不同而错位。
- 元素间距用容器 `gap`（flex/grid）统一控制，避免「某颜色标签多一块 margin」
  的隐式偏移；`.industry-cell .tag` 这类局部覆盖若已存在，全局 `margin` 就是
  死代码 + 陷阱。
- 新增一列复用现有 `.tag` 体系时，先 grep 该颜色的全局规则有无布局副作用
  （`grep -n "tag\." *.vue`），再决定是否需要为该列单独加容器。

## 列表页客户列：客户ID + 客户名称双列约定

[来源: 2026-10-30 — 计费规则页「客户」列过宽且缺客户ID，对齐余额管理页]

**约定**：凡需展示「客户」的列表页，一律拆成 **客户ID（`company_id`）+ 客户名称** 两列，
不要用单个宽列把两者挤在一起。已对齐页面：余额管理（`BalanceTable.vue`）、
客户管理（`CustomerTable.vue`）、计费规则（`PricingRules.vue`）。

| 列 | key | width | 样式 |
|---|---|---|---|
| 客户ID | `company_id` | 64 | `.cust-id`：`font-variant-numeric: tabular-nums` + `--muted` 色 + 13px |
| 客户名称 | `customer_name` | 172~200 | `.cust-name`：`font-weight: 600` + `--ink` 色；超长名需配 `ellipsis: true, tooltip: true`（客户管理/计费规则 172，余额管理 200） |

**要点**：
- **客户ID 列只展示 `company_id`（客户编号），绝不以 DB 内部主键 `customer_id` 兜底**。
  两个字段语义不同：`company_id` 是对外可读编号（导入/导出/搜索的主键列），
  `customer_id` 是 DB 自增主键（用户不可见）。`company_id` 为空就显示空，
  详见 `BalanceTable.test.ts` 的「客户ID 列只展示 company_id，不回退 customer_id」用例。
- 后端列表接口必须显式序列化 `company_id`。计费规则页曾只返回 `customer_id`，
  前端只能拿 DB 主键凑数，误导用户。新增/改造客户相关列表接口时，
  先确认 `company_id` 在响应里（参照 `pricing.py` 列表与 `balances.py`）。
- `customer_name` 为空时显示 `-`（`.subtle`），**不要**拼「客户123」这类
  含 DB 主键的兜底文案（客户ID 已独立成列，再拼一次是冗余且误导）。
- **套餐类型/有效期列按真实数据实测定宽**（2026-12-21 计费规则页）：
  `package_type` 真实值形如 `T7000-1000`，拼「 套餐」后的 `.tag` 宽约 119px；
  有效期文本为 `YYYY/MM/DD 至 YYYY/MM/DD`（斜杠格式）约 168px。`PricingRules.vue`
  据此设 `package_type` 146、`effective_date` 196，并把 `customer_name` 200→172
  （配 `ellipsis + tooltip` 防止长公司名压列）；改后同步 `scroll.x` = 各列 width 之和。

#### 适用范围与明细类接口的「内部/外部」分列

[来源: 2026-11-17 — 同步日志「执行信息」抽屉先因把公司ID与客户名拼进同一列、
独立的「公司名」列又只渲染外部 `company_name`，导致占多数的内部客户行
（费用计算/订单保存明细）名称无处展示；经产品确认后定为
「一列内部、一列外部、各列 ID 与名称同格」口径]

- 双列约定**不限于列表页**：抽屉（`a-drawer`）、弹窗（`a-modal`）内的
  `a-table` 同样适用。新建表格前先查本节。
- 标准列表页（余额管理/客户管理/计费规则）维持上文「客户ID 列 + 客户名称列」
  两列拆分，不要在单列里既放 ID 又放名称后又让名称无处展示。
- 明细类接口同时带回**内部与外部两组客户维度**时（字段语义见
  `frontend/src/api/syncTasks.ts` 的 `SyncLogDetail` 注释），按数据来源分两列，
  每列内 ID 与名称同格（` · ` 分隔，缺失一方省略，全空 `-`）：

  | 列 | 字段 | 来源 |
  |---|---|---|
  | 公司ID | `company_id · customer_name` | 内部客户（customers 左连） |
  | 外部 | `external_customer_id · company_name` | 外部 MySQL（group_type / owner_company） |

- 两列**互不兜底**：内部名称不得落入「外部」列，外部名称不得落入「公司ID」列。
  同一条明细通常只有一列有值（费用计算/保存成功走内部列，订单未匹配走外部列）。
- 四种展示形态（`ID · 名称` / 仅 ID / 仅名称 / `-`）由共用函数
  `formatIdName(id, name)`（`SyncLogDetailDrawer.vue`）统一产出，
  禁止每个 slot 各写一套 `v-if` 分支。
- 回归测试：
  `frontend/src/views/system/components/__tests__/SyncLogDetailDrawer.companyColumn.test.ts`
  覆盖四类明细形态（费用计算/订单未匹配/保存失败/任务级）的分列断言。

### DataTable 列宽陷阱：`scroll.x` 要略大于容器宽度

`DataTable` 底层 `a-table` 用 `table-layout: fixed`，当 `scroll.x` **小于**表格容器
实际宽度时，各列会被**等比拉伸**（例：916px 内容铺进 1086px 容器 → 全部 ×1.185，
配置 64px 的客户ID 实际显示 78px），与参照页面对不齐。

- 设 `scroll.x` 时**量一下页面表格容器宽度**（`.arco-table` 的
  `getBoundingClientRect().width`），让 `scroll.x ≥ 容器宽度`。
- 列宽对齐不要只看 `columnDefs` 的配置值——配置 64/200 但显示 78/243 是拉伸，
  不是配置生效。验证必须读 `.arco-table-th` 的实际 `getBoundingClientRect().width`。
- **`scroll.x` 取「各列 width 之和 + 每列 1px 边框」即精确铺满**，不要拍脑袋给整数。
  实测（2026-11-02 结算单管理页，9 列 + selection 40 + action 175）：
  `40 + 214+180+190+104+76+110+108+78+158 + 175 = 1440`，与
  `.arco-table-th` 实测宽度合计（215/181/191/105/76/111/109/78/159/175，各 +1px）完全吻合。
  给 1410/1500 这类值会分别造成列被拉伸或尾部空白。
- **容器宽度远小于列宽总和时横向滚动条必然出现**，这是既有状态而非回归：结算单页
  容器仅 1325px（1600 视口）/1165px（1440 视口），列总和 1440px。改动前 `scroll.x=1410`
  同样溢出。要让滚动条消失只能缩减列宽，属产品取舍，不要为「消除滚动条」盲目调大
  `scroll.x`（那只会增加滚动量）。

### 列宽必须按真实数据格式实测，重叠判定用几何边界

[来源: 2026-11-11 — VR 结算单「结算单号」列按 13 字符样例定宽，真实单号 22-24
字符，溢出 32-47px 压住客户列]

定列宽时的常见错误是拿**手写的短样例**测宽。VR 结算单号真实格式由后端生成
（`backend/app/services/vr_settlement.py`）：

```python
settlement_no = f"VR-{cst_today().strftime('%Y%m%d')}-{customer_id}-{random_code}"
# VR-20261111-1234567-A3F9 → 24 字符，13px/600 实测宽 201px（真实字体）
# 同上串在 fallback 字体（拦了字体 CDN）下仅 177px —— 差 24px 足以漏判溢出
```

按 `VR202611-0001`（13 字符、99px）定的 150px 列宽在真实数据下溢出 40px，
span 右边界越过客户列左边界——表现为「结算单号压住客户名」。

**规则**：

1. **取样例先看生成逻辑**：列内容由后端生成（编号、拼接串）或格式化函数产出
   （`formatDateTime` 含秒 = 19 字符）时，必须从生成代码或真实响应取最长样例，
   不凭印象手写。
2. **列宽 = 最长文本宽 + 单元格左右 padding**。本项目 Arco 表格实测
   `tdWidth - contentWidth = 20`（左右各 10），可直接用
   `contentEl.clientWidth` 作为可用宽度。
3. **重叠判定用几何边界，不是溢出量**：断言
   `内容元素.right <= 相邻列.left`。只比 `scrollWidth > clientWidth` 会漏掉
   「已经压到相邻列但还没超出单元格」的情形，也看不出压了谁。
4. **列宽之和 = `scroll.x`，且由内容决定**：`scroll.x` 是各列宽之和的同步值，
   不是硬约束。为「保持历史总宽」压缩列宽，换来的是内容溢出；正确做法是让
   总宽随内容增长（本项目 VR 列表从 1440 调到 1484，横向滚动多 44px 是合理代价）。
5. **验证矩阵覆盖全部状态**：操作列按钮数随状态变化（本项目 VR 结算单最多
   3 个按钮、最宽组合 186px），只测一种状态会漏掉最宽组合。
6. **测量必须用真实字体，不要拦字体 CDN**：E2E 里常见的
   `page.route('https://cdn.jsdelivr.net/**', route => route.abort())` 会让页面
   退回 fallback 字体，文本宽度偏窄 10-25%，据此定宽必然漏判。VR 单号 24 字符
   在 fallback 下 177px、真实字体下 201px——按 177 定的 204 列宽在真实浏览器里
   溢出 17px 并压住客户列 7px。要拦 CDN 就只拦 API，字体必须放行。
7. **断言定位用内容元素反查，不用列索引**：`tds[1]`、`tds[7]` 依赖列顺序与可见性，
   列设置（`storage-key` 持久化）隐藏任意列后索引即错位。改用
   `span.closest('.arco-table-td')` 从内容元素反查所属单元格。
8. **状态列（tag 徽章）列宽 = 最长状态文案的 tag 宽 + 20px**，不能按列名或最短
   文案估。`.tag`（`frontend/src/styles/global.css`）为
   `inline-flex; white-space: nowrap; padding: 4px 8px; font-size: 12px; font-weight: 700`，
   带 `.status-dot`（6px + `margin-right: 4px`）时 7 汉字 =
   `12×7 + 6 + 4 + 16 = 110px`，列宽至少 `110 + 20 = 130px`。结算单管理页曾配 78px，
   「待运营经理确认 / 待销售经理确认」溢出 42px 压住「创建时间」列
   （2026-11-11 修复：`width` 78 → 136，`scroll.x` 1440 → 1500）。
   - **td 无 `overflow: hidden`，徽章也不会走 ellipsis 分支**：列宽不足时不裁剪、
     不省略，而是直接覆盖相邻列——表现为「两列文字重叠」，比截断更难被发现；
     给徽章列加 `ellipsis`/`tooltip` 无效，只能给足列宽。
   - 状态枚举文本改动（`frontend/src/constants/*Status.ts`）后必须回算列宽：
     取该 map 里最长文案按上式核对，最长文案通常是最长的「待 XX 确认」类状态。
   - **只在 `scroll.x` 固定宽度的表格里成立**：`a-table` 不传 `scroll.x` 时是内容自适应
     布局，列宽会随徽章撑开（实测客户详情「结算单」tab：文案换成 7 汉字后
     td 从 120 自动长到 142，不溢出）。风险仅存在于 `table-layout: fixed` +
     `scroll.x` 的表格（`DataTable` + 手填列宽），排查时先看有没有 `scroll.x`。

回归用例：`test_visual_regression.spec.ts` 的
`A24: VR列表关键列宽不得重叠或截断`（真实格式 18/22/23/24 字符 + 10 汉字客户名 +
多状态 fixture，断言单号右边界、客户名不截断、状态标签宽度、操作按钮行数、
其余列横向溢出）。
`A25: 结算单状态列不得压住创建时间列`（8 种状态 fixture，断言状态徽章不超出
所属单元格、不越过「创建时间」列表头左边界、不折行；用表头文本定位列，
不依赖 td 索引）。

### 操作列宽度按内容自适应：`scroll.x: 'max-content'` + 列不设 `width`

[来源: 2026-12-21 — 结算单管理页操作列固定 174px，「客户确认 / 回退 / 取消」三按钮
被挤成两行（「取消」换行）]

**触发条件**：操作列的按钮**数量与文案随行状态变化**（草稿 = 提交/取消/删除，
待运营确认 = 运营确认/回退/取消……）。写死 `width` 只能对准某一种组合，任何一种
组合超宽就折行——而折行在 `table-layout: fixed` 下不会报错、不会 ellipsis，只是视觉崩坏。

**做法**（本项目已验证，`Invoices.vue`）：

```ts
// 操作列不设 width
{ key: 'action', title: '操作', slotName: 'action', fixed: 'right' as const }
```
```vue
<DataTable :scroll="{ x: 'max-content' }" ...>
```

**机制**：`DataTable.vue` 的 `scroll` 类型已允许 `string`（Arco 原生支持）。
`max-content` 让表头/内容 `width` 按内容计算，`table-layout: fixed` 下：

- 有 `width` 的列（其余数据列）由 `table-col-group.js` 写成 `width = min-width = max-width`
  三重固定，**不受影响**，列宽与固定 `scroll.x` 时一致；
- 无 `width` 的操作列按内容 max-content 撑开；
- `fixed: 'right'` 的 sticky 定位仍正确（实测 `td.right === 容器 right`，无缝隙/重叠）。

**实测（1440 视口，12 行数据）**：

| 指标 | 修复前 `x: 1722` + `width: 174` | 修复后 `x: 'max-content'` + 无 width |
|---|---|---|
| 操作列实宽 | 175 | 194 |
| 按钮内容宽 | 170（客户确认 70 + 回退 46 + 取消 46 + 2×4 间距） | 170 |
| 折行行数 | 12 / 12 | 0 / 12 |
| 其余列 th 宽度 | 214/180/90/132/190/104/76/110/108/136/158 | 同左（仅“最终结算金额”被浏览器分摊 +10，无害） |

**取舍**：

- 内容宽度随页内最宽行变化 → 列宽/总宽会**轻微跳动**（翻页后按钮组合不同时）。
  要求宽度绝对稳定（避免横滚位置抖动）时，改用固定值 = **全部状态最长组合**取最大值
  并把该组合写进注释（结算单管理 / VR 结算单 / CRM 充值三页 2026-12 前即此法：
  174 / 220 / 140，均已改为自适应）。
- `scroll.x: 'max-content'` 时表格总宽由内容决定，不再有「`scroll.x` 略大于容器宽度」
  的拉伸问题；但也**不要**在同页混用数字与 max-content 的心智模型。

**验证方法（无 E2E 也能查）**：读操作列每个 `td` 内 `button` 的
`getBoundingClientRect().top` 去重数，`> 1` 即折行；同时断言
`td.right === 容器.getBoundingClientRect().right` 确认固定列贴边。

### ellipsis + tooltip 对 slot 渲染内容同样生效

`columnDefs` 加 `ellipsis: true, tooltip: true` 后，`tableColumns` 必须把两个字段
透传给 `DataTableColumn`（`DataTable.vue` 已支持，缺了就静默失效）。对**自定义
slot 渲染**的列（如客户列）同样生效——Arco `table-td.js` 在
`ellipsis && tooltip` 时把内容包进 `AutoTooltip`，DOM 表现为
`<span class="arco-auto-tooltip arco-table-td-content">`（**不是**
`arco-table-text-ellipsis`，后者只在 `ellipsis` 单独为 true 时出现）。

- 验证方式：给该列造一条超长数据，检查 `.arco-auto-tooltip` 的
  `overflow:hidden; white-space:nowrap`，且 `scrollWidth > clientWidth`；
  hover 后 `.arco-tooltip-content` 文本 = 完整值。
- 不溢出的行不挂 tooltip（AutoTooltip 只在溢出时渲染），这是预期行为。

## 列表页关键字搜索：单一入口 `CustomerSearchInput` + placeholder ↔ 后端 keyword 同源

[来源: 2026-11-11 — VR 结算单页筛选栏并排两个搜索（自由文本 `a-input` + `CustomerAutoComplete`），
与结算单管理页不一致；且后端 keyword 原先不认客户 ID]

**现象**：`VrSettlements.vue` 筛选栏同时放了 `a-input`（`keyword`，占位「结算单号 / 客户名称」）
和 `CustomerAutoComplete`（`customer_id`）。用户「搜客户」时两个框口径不同：一个按名称模糊、
一个按 `customer_id` 精确。同类列表页（结算单管理 `InvoiceFilters.vue`、余额管理
`BalanceFilters.vue`、计费规则、客户分析）早已统一为**一个** `CustomerSearchInput`。

**约定**：

1. 列表页关键字搜索**只允许一个入口**：`@/views/customers/components/CustomerSearchInput.vue`
   （`v-model` 绑 `filters.keyword`，`@search` 触发查询）。不要同时再放 `CustomerAutoComplete`——
   后者是**表单里的客户选择器**（新增/编辑/生成结算单），不是列表筛选项。
2. **placeholder 逐项列出后端真实支持的字段**，不多不少。VR 结算单：`搜索客户名称 / 客户 ID / 结算单号`，
   对应 `VrSettlementService.get_settlements` 的 `or_` 三分支（`Customer.name.ilike` /
   `cast(Customer.company_id, String).ilike` / `VrSettlement.settlement_no.ilike`）。
3. 文案不硬编码在组件里：`CustomerSearchInput` 提供 `placeholder` prop（默认「搜索客户名称 / 公司 ID」），
   页面按自己的检索维度传值。复用该组件前先确认默认文案是否成立。
4. 「客户 ID」永远指 `company_id`（对外编号），不是 DB 主键 `customer_id`（见上节
   「列表页客户列：客户ID + 客户名称双列约定」）。

**自检**（改任何列表搜索框后）：

- [ ] 页面内 `grep CustomerSearchInput` 只命中一个搜索控件
- [ ] placeholder 的每个搜索维度在 service 的 keyword 过滤里都有对应分支
- [ ] 集成测试对每个维度各断言一次命中（VR：`test_list_filter_by_status_and_keyword`
      覆盖结算单号 / 客户名称 / 客户 ID）
- [ ] 数字关键词用 `cast(company_id, String).ilike`（与 `services/customers.py` 同口径），
      不要用 `company_id == int(kw)`——名称与单号可能纯数字，转 int 会漏掉名称/单号分支

**已知同类缺口（未修，勿照抄参考页的后端实现）**：

- 结算单管理 `InvoiceService.get_invoices`（`backend/app/services/billing.py`）keyword 只
  `Customer.name.ilike`，但页面搜索框承诺「客户名称 / 公司 ID」→ 直接输公司 ID 不命中
  （只有从联想下拉选中客户名才生效）。
- 计费规则列表（同文件 keyword 分支）同样只匹配名称。

> 教训：**「参考某某页面」只能参考 UI 结构与样式，不能连带参考它的后端实现**——参考页本身
> 可能存在「UI 文案承诺 ≠ 后端 keyword 分支」的缺口，照抄会把缺口一起继承。落地前先核对参考页
> 的 placeholder 与它 service 的 `or_` 分支是否一一对应，再决定要不要比参考页做得更完整。

## 列表列文件图标：状态指示不可点击，同构列跨页必须对齐

[来源: 2026-11-05 — VR 结算单列表「文件」列图标可点击跳转，用户反馈去除]

**现象**：VR 编辑费用结算页（`VrSettlements.vue`）列表「文件」列中，明细文件
生成成功后渲染为 `<a :href="detail_file_path" target="_blank">📄</a>`，用户点击
图标即跳转/下载文件链接。而普通结算单页（`Invoices.vue`）同列本就是纯
`<span title="明细文件已生成">📄</span>` 状态指示——**两页同构列行为不一致**，
列表场景下可点图标属误导性交互（用户以为有操作，实际只是状态）。

**根因**：VR 页由普通结算单页复制改造而来，改造时给文件列「加了下载便利」
（span → a），但**两页无共享列定义**，平行演进必然漂移；普通单页侧从未跟进。
本质是「有文件路径 ⇒ 应提供下载入口」的隐式假设，未区分**列表=状态指示区**、
**抽屉/弹窗=操作区**两个语义层。

**规则**：
- **列表列中的文件/附件图标一律纯展示**（`<span>` + `title`），不可点击；
  下载入口只放详情抽屉/弹窗附件区（显式文字链接，如「当前附件」「下载明细」）。
  已验证正确的现存实现：`Invoices.vue` detail_file 列、
  `VrSettlementDetailDrawer.vue` 附件区。
- **同构列跨页必须对齐**：VR 结算单与普通结算单是同一业务的两个平行列表页
  （同状态机、同操作集、同列集），改一页的列定义/交互时，**必须 grep 另一页
  的同名列并同步**（`grep -n "detail_file" src/views/billing/`），不允许
  「只改一页」。同理适用于其他成对页面（如后续新增的结算单变体页）。
- 新增/改造列交互前先问：这个交互属于**状态指示**（列内）还是**操作**（按钮/
  链接）？列内图标承载操作是漂移高发区——操作请挪到抽屉或用带文字的按钮。

**验证方式**：浏览器实测列表页 `document.querySelectorAll('td a[href]').length`
应为 0（无文件的行动态列除外）；对比修复前后同状态行的 DOM 标签
（`a` → `span`）。

## 列表行点击 ≠ 进入详情：详情只能由显式按钮触发

[来源: 2026-12-02 — 客户管理列表点击任意行会自动打开「客户 360 预览」抽屉，用户反馈取消，仅保留操作列「详情」按钮]

**现象**：`CustomerTable.vue` 同时存在两条进入预览的路径：`DataTable` 的
`@row-click`（整行任意位置）与操作列「详情」按钮，两者都 `emit('view')`。
行点击是隐式交互：拖动滚动、选中文字、点空白处都会误触，且与行内复选框/
按钮语义冲突，用户要求移除。

**根因**：列表从旧的 `<tr @click>` 迁移到 `DataTable` 时，把「整行可点」
当成理所当然的能力一并保留，未区分**行 = 选择/展示区**、**操作列 = 操作区**。
`DataTable` 本身提供 `row-click` 冒泡是通用能力，但业务表格不应对它绑业务动作。

**规则**：
- 列表行的点击语义只有「选择（复选框）」，**禁止**用 `@row-click` 触发
  详情/预览/编辑等业务动作；进入详情一律由带文字的显式按钮（「详情」）触发。
- 行内操作按钮继续使用 `@click.stop`，避免未来误加行级监听时冒泡串扰。
- 行 class 不要附加 `cursor: pointer` 等可点击视觉暗示；只有状态高亮
  （如高风险红底 `row-warning`）可以保留。
- 通用组件（`DataTable.vue`）的 `row-click` 事件声明按需保留，但使用方
  必须能指出「哪个业务动作需要整行点击」；没有明确需求就不接。

**验证方式**：浏览器打开 `/customers`，点击行内非按钮单元格，断言
`.preview-drawer.open` 数量为 0；再点击该行「详情」按钮，断言抽屉打开。
单测见 `CustomerTable.test.ts`「CustomerTable - 行交互」。

## a-table 排序词表映射：Arco `ascend/descend` → 后端 `asc/desc`

[来源: 2026-10-31 — 客户管理页点击表头排序报 `Invalid sort order: ascend`]

**现象**：客户管理列表点击任意可排序列头，请求报错 `Invalid sort order: ascend`，列表无法排序。

**根因**：Arco `a-table` 三态排序词表是 `'ascend' | 'descend' | ''`，`DataTable.vue`
把 `sorter-change(dataIndex, direction)` **原样透传**给页面组件（见 `DataTable.test.ts`
的「sorter-change 冒泡到宿主组件监听器」用例，透传的就是 `'ascend'`）。若页面组件
把 `direction` 原样 emit 出去，下游 `useCustomerList.handleSort` 会用
`direction as 'asc' | 'desc'` 断言把 `'ascend'` 当真存进 `sortOrder`，`buildParams`
遂发出 `sort_order=ascend`；后端 `services/customers.py` 严格校验
`sort_order in {"asc","desc"}`（`VALID_SORT_ORDERS`）直接抛 `ValueError`，
路由转 `{code:40001}`。

**约定**：**排序词表映射必须在组件 emit 出口完成**（页面组件的 `onSorterChange`），
不要把 Arco 词表透传进 composable / 请求层。composable 的
`sortOrder: ref<'asc'|'desc'>` 与 `handleSort` 都按后端词表设计，`as` 断言只是掩盖类型错配。

```ts
// CustomerTable.vue onSorterChange（正确）
const onSorterChange = (dataIndex: string, direction: string) => {
  if (direction !== 'ascend' && direction !== 'descend') {
    emit('sortChange', '', '') // 清除排序，见下方陷阱
    return
  }
  const order = direction === 'ascend' ? 'asc' : 'desc'
  emit('sortChange', dataIndex, order)
}
```

> **Warning（取消排序回传列 key，不是空串）**：实测 a-table 第三态（取消排序）回调的
> `direction` 是 `''`，但 **`dataIndex` 仍回传列 key**（如 `('company_id', '')`），
> **并非** `('', '')`。若把 `dataIndex` 直接透传，取消排序时会 emit `('company_id', '')`——
> 语义矛盾（有字段却无方向）。必须在取消分支显式 `emit('sortChange', '', '')`，
> 与 `BalanceTable.vue#242-249` 的既有契约保持一致。`handleSort` 只据 `direction`
> 判空恢复默认排序、忽略 `dataIndex`，故两种写法都不会把非法值发给后端，但 `('', '')`
> 才是干净且跨组件一致的契约。

**为什么仅客户页报错**：`balances.py#890` 与 `invoices.py#139` 在路由层把无效 `sort_order`
归一化回 `asc`/`desc`，掩盖了前端词表不一致；`customers.py#124` **不归一化**，直接交给
service 严格校验才暴露。**新增排序列表时，即使后端会兜底，也应在组件出口映射词表**，
不要依赖后端归一化——否则换个不归一化的后端就复现同类 bug。

**回归测试**：`views/customers/components/__tests__/CustomerTable.test.ts` 点击「客户ID」
表头三次，依次断言 emit `['company_id','asc']` / `['company_id','desc']` / `['','']`。
新增可排序列表一律补这套三态断言，锁死词表映射。

---

## 状态机时间线：共享哑渲染层 + 共享状态推导（单一 owner）

**模式**（2026-11-03 落地，2026-11-04 收敛状态推导）：

- `components/common/timelineStatus.ts`：**状态推导的单一 owner**。
  `resolveTimelineNodeStyle(node, status, hasTime)` 输入节点定义（field/label/statusKey/operatorField/detailParts）
  与单据 status，输出 `dotColor` / `textClass`；`TIMELINE_STYLES` 是四种配色
  （current/completed/pending/cancelled）的唯一常量源。规则：
  completed 终态全部 completed、无 current；cancelled 时流程节点按 completed 展示，取消节点由调用方
  以 `TIMELINE_STYLES.cancelled` 追加；其余状态 `statusKey` 命中 `status` 的节点为 current，
  已发生但未命中的为 completed，无时间戳的为 pending。
- `components/common/StatusTimeline.vue`：**哑渲染**，props 只收 `events: TimelineEvent[]`
  （label/time/operator/detailParts/dotColor/textClass），不含任何业务判断
- 业务 wrapper（`components/invoice/InvoiceTimeline.vue`、`components/vr/VrSettlementTimeline.vue`）：
  只保留流程节点表（field/label/statusKey/operatorField/detailParts）与数据映射（时间格式化、操作人、
  减免历史），**禁止**各自实现 `allCompleted` / `currentRemIndex` / `isCurrent` / `dotColor` 判定；
  颜色一律取自 `TIMELINE_STYLES`
- 新单据类型接时间线 = 新建 wrapper + 节点表，**不要复制整条渲染链，也不要复制状态判定**

**completed 终态判定陷阱（2026-11-03 一天内复发两次）**：

旧判定 `isCompleted = timeValue && index !== currentRemIndex` 在 completed 终态把末节点误判为未到达灰色。
VR 侧随时间线新建时修，Invoice 侧随后又单独修一次——根因是判定在两个消费方各存一份。
现状唯一实现是 `resolveTimelineNodeStyle`：`status === 'completed'` 直接返回 completed，不存在 current 分支。

```ts
// 共享层（唯一实现）
if (!hasTime) return TIMELINE_STYLES.pending
if (status === 'completed' || status === 'cancelled') return TIMELINE_STYLES.completed
return node.statusKey === status ? TIMELINE_STYLES.current : TIMELINE_STYLES.completed
```

回归测试：`components/common/__tests__/timelineAssertions.ts` 的 `expectCompletedTerminalTimeline()`
被 `components/invoice/__tests__/InvoiceTimeline.test.ts` 与
`components/vr/__tests__/VrSettlementTimeline.test.ts` 的 completed 用例共同复用，断言末节点为
`completed-event` 且无 current/pending。新增时间线 wrapper 必须接入同一共享断言——
旧缺陷正是「只有中间态测试、缺终态断言」才得以潜伏。

**测试要求**：新时间线 wrapper 必须覆盖三态——已完成全绿（终态无 current）、
当前节点蓝色高亮、取消末位红节点；减免历史插在「创建」节点之后（后端倒序返回需反转）。

---

## 共享组件外观归属：样式必须随结构一起搬 + 专属根类名（2026-11-03 减免历史样式二次不一致）

**现象**：`DiscountHistoryTable.vue` 抽成共享组件、两个详情抽屉（VR 结算单 / 结算单管理）
同时接入后，两处渲染仍不一致——结算单管理侧的历史表格**多一圈边框 + 15px 圆角**，
标题字号也不同（16px/600 vs 14px/700）。用户实测发现，第一轮"统一"只统一了结构。

**根因（Vue 3 scoped 的穿透规则）**：scoped 样式编译后为 `.sel[data-v-parent]`，而
**子组件的根元素同时带父组件的 scope id**。共享组件的根元素原本叫 `.table-wrap`：

- 结算单管理抽屉父组件保留 `.table-wrap { border: 1px solid var(--line); border-radius: 15px; }`
  （给「计费明细」表用）→ **穿透命中**共享组件根元素 → 历史表格被"美化"
- VR 抽屉父组件的 `.table-wrap` 在抽组件时被删掉 → 同一个组件裸奔

组件内部的 `table/th/td` 不是根元素，不带父 scope id，所以父规则不命中——**只有根元素被穿透**，
这正是"看起来结构一样、外框却不同"的原因。

**契约（抽共享展示组件时逐条执行）**：

1. **外观归属单一**：组件要么自带**全部**外观（标题、外框、边框、圆角、单元格样式），
   要么完全不带；**禁止**"结构在组件、装饰在父组件"——两侧父组件样式必然漂移。
2. **根元素用专属类名**（如 `.discount-history`），**不要复用**父组件里已有的通用类
   （`.table-wrap`/`.table`/`.detail-section`/`.section-header`），否则父 scope id 必然穿透。
3. **父组件模板不再包裹**：`<DiscountHistoryTable v-if="list.length > 0" :histories="list" />`，
   不要再套 `<div class="detail-section"><div class="section-header"><h3>…</h3></div>`——
   区块标题由组件自带，否则标题样式仍是父组件的（字号/字重继续漂移）。
4. **验收用 computed style 结构化对比**，不能只看截图：
   取同一组属性（标题 fontSize/fontWeight/color/margin、容器 border*/borderRadius/overflow、
   单元格 padding/borderBottom/textAlign/whiteSpace、金额色、列宽）逐项比对，
   输出 `none — 完全一致` 才算通过。注意排除 `getBoundingClientRect` 尺寸项
   （行数不同导致的差异不是样式差异）。

**修复后基线（两处完全一致）**：标题 `16px/600/var(--ink)` + header `flex/space-between`
`margin-bottom:12px`；容器 `1px solid var(--line)` + `border-radius:15px` + `overflow:auto`；
表格 `13px`、`th/td padding 8px 10px`、`border-bottom 1px #e5e7eb`、列宽 `160/110/316/100`。

**同类残留**：抽屉级 `.section-header h3` 也必须两侧一致（本次把 VR 侧 14px/700 对齐为
16px/600 + `color: var(--ink)`），否则同一抽屉内「操作记录」标题仍与另一侧不同。

---

## 平行详情页外观一致性：抽屉级公共样式必须单源（2026-11-03 VR 结算单 vs 结算单管理整体样式）

**现象**：抽完共享组件后，用户再要求「两个详情抽屉**整体样式**一致」，实测仍有 12 处差异——
内容区间距 16px/24px、标题 18px/20px（且 VR 未设 `color: var(--ink)`）、
**VR 状态条完全没有背景/边框/圆角**（模板有 `.flow-steps` 但样式区无该规则）、
steps 标题 16px/13px、description `maxWidth 140px/clip` vs `100px/ellipsis`、
「操作记录」标题头 `block` vs `flex/space-between + margin-bottom:12px`、
最终金额 14px/600 vs 16px/700、`.subtle` `#94a3b8` vs `var(--muted)`、
附件链接无/有下划线、操作区 `flex-wrap + padding-top:8px + var(--border)` vs
`flex-end + 16px + var(--line)`、按钮 padding `9px 12px` vs `9px 16px`（且 VR 无 transition、
`.btn.disabled` 缺 `pointer-events:auto` 与 `:hover` 保持主色）。

**根因**：两个平行抽屉各自维护一份几乎相同的 CSS（C 类：变更传播失败），
没有单一来源——只修一侧就会再漂移。**只对齐数值不算修复**。

**方案：公共规则抽到 `frontend/src/styles/detail-drawer.css`，两组件在 `<style scoped>` 内 `@import`。**

**已实测的关键事实（勿再试探）**：

1. Vite + `@vitejs/plugin-vue` 会把 `<style scoped>` 里的 `@import` **内联进该 scoped 块**，
   随后统一加 scope id。CSSOM 验证：共享的 24 条规则**全部**带 `[data-v-*]`，**0 条泄漏为全局**；
   列表页自有的 `.btn { padding: 9px 12px }` 未被共享的 `9px 16px` 覆盖。
2. `@import` 必须位于 style 块**最顶部**（仅注释可前置），否则 CSS 规范要求浏览器忽略它。
3. **`:deep()` 不能放进共享文件**——它是 SFC 编译期语法，@import 内联与 scoped 插件的执行顺序不可依赖。
   `:deep(.arco-steps*)` 三条仍各组件内联维护（重复但短，且是 Arco 内部结构）。
4. 组件特有规则留在各自文件：VR 的 `.remark-text`；Invoice 的 `.table-wrap/.table`、
   `.amount`、`.pricing-*`、`.rule-detail`、`.empty-state` 等。

**明细文件区必须同构**（2026-11-03 补）：两个抽屉都用
`.detail-file-section`（flex/align-center/gap 8px）+ `.file-status.{completed|generating|failed|pending}`
+ `.btn.btn-sm`（padding 4px 10px / 12px / radius 8px）「下载明细」按钮，三者均在 `detail-drawer.css` 单源。
**禁止**用裸 `<a>` 链接下载（VR 侧曾如此：`<a :href="detail_file_path" download>{{ detail_file_name }}</a>`，
既无状态文本也无按钮，与结算单管理的按钮交互不一致）。VR 明细文件是创建时上传的静态文件，
无生成状态机，只用「✅ 已生成 / — 无明细文件」两态，且无「重新生成」按钮（那是 Invoice 专属）。
下载实现：`document.createElement('a')` + `href = detail_file_path` + `download = detail_file_name` + `target="_blank"`，
同源 `/uploads/**` 由 vite proxy 转发后端静态服务。

**契约**：

1. 抽屉级公共类（`.drawer-content`/`.detail-title`/`.flow-steps`/`.flow-cancelled`/
   `.section-header`/`.amount-final`/`.text-danger`/`.text-success`/`.attachment-link`/
   `.subtle`/`.action-section`/`.detail-file-section`/`.file-status.*`/`.btn` 系列含 `.btn-sm`）
   **只允许在 `detail-drawer.css` 定义一次**；
   组件内不得再出现同选择器（重复定义 = 下次漂移的入口）。
2. 新增/修改抽屉公共样式，**只改共享文件**；改完必须复测两个抽屉。
3. 删除某侧不再使用的规则时，先确认另一侧也不依赖（`grep` 类名在模板中的出现）。
4. **验收两步**，缺一不可：
   - **一致性**：同一组元素在两抽屉取 computed style 逐项 diff（`drawer width`、`content gap`、
     `title fontSize/fontWeight/color`、`flow background/border/borderRadius/padding`、
     `step title/description fontSize+maxWidth+textOverflow`、`section-header display/justifyContent/marginBottom`、
     `h3 fontSize/fontWeight/color`、`amount-final fontSize/fontWeight/color`、`subtle color`、
     `action-section justifyContent/paddingTop/borderTopColor`、`btn padding/borderRadius/fontWeight/transitionDuration`、
     descriptions label/value 的 `padding/backgroundColor/fontSize`），输出 `none — 完全一致`。
   - **无泄漏**：遍历 `document.styleSheets` 收集匹配 `.btn|.drawer-content|.action-section|.section-header`
     的规则，断言全部含 `[data-v-`；再抽查一个列表页按钮 padding 未被共享值覆盖。
5. 数据差异导致的「元素缺失」（如某单据无减免 → 无 `.subtle` 节点）**不是样式差异**，
   换一个含该元素的单据复测，不要为了对齐往抽屉里塞占位元素。

**修复后基线（两抽屉 computed style 完全一致）**：`drawer 720px`；`content gap 24px`；
`title 20px/700/rgb(15,23,42)`；`flow bg rgb(248,250,252) + 1px rgb(226,232,240) + radius 12px + padding 16px 20px 6px`；
`step title 13px`；`step desc 12px/maxWidth 100px/ellipsis/nowrap`；
`section-header flex/space-between + margin-bottom 12px`；`h3 16px/600`；
`amount-final 16px/700`；`action-section flex-end + padding-top 16px + 1px var(--line)`；
`btn padding 9px 16px + radius 12px + transition 0.2s×3`；`desc label/value padding 3px 20px`；
`detail-file-section flex/gap 8px` + `btn-sm padding 4px 10px/12px/radius 8px`（「下载明细」两侧一致）。

---

## 受控 file-list 与上传错误处理契约（2026-11-03 三弹窗同款缺陷修复）

**Bug 症状**：创建/编辑弹窗选择附件后，「移除」按钮点击无效（文件条目残留）；上传失败时只显示统一文案「附件上传失败」，真实原因（无权限 / 大小超限 / 类型不符）不可见。

**两条契约**（`a-upload` + 手动上传模式）：

1. **`@change` 必须无条件同步受控列表**——Arco 在用户点移除时回传**空数组**，
   守卫 `if (list.length > 0)` 会把这次清空忽略掉：

   ```ts
   // 错误（三处同款缺陷）：移除无效
   const handleFileChange = (list) => {
     if (list && list.length > 0) form.attachment = list[0].file
   }

   // 正确：空数组自然落到 undefined，选中/移除语义统一
   const handleFileChange = (list) => {
     form.attachment = list?.[0]?.file
   }
   ```

2. **上传失败的 catch 必须走 `handleError(error, fallback)`**——禁止
   `catch { Message.error('统一文案') }`。拦截器已把后端错误归一为
   `{ code, message }`，`getUserFriendlyMessage` 对 400 类（参数/业务错误）
   **透传后端 message**；吞掉它等于把「文件大小超过限制 (20MB)」「不支持的文件类型」
   「您没有执行此操作的权限」降级为无法行动的统一文案：

   ```ts
   // 正确
   } catch (error) {
     handleError(error, '附件上传失败') // fallback 仅在错误形状无法解析时生效
     return false
   }
   ```

**系统性排查结论**（break-loop）：全仓 `catch { Message.error(...) }` 模式 10 余处，
按场景分类处理——

| 场景 | 位置 | 处置 |
|---|---|---|
| 附件上传（3 处） | `VrSettlementCreateModal` / `DiscountEditModal` / `SubmitModal` | **已全部修复**（2026-11-03） |
| 页面数据加载失败 | `Profile.vue` 等 | 保留 fallback（加载类无更细粒度后端文案可透传） |
| 下载/导出失败 | `InvoiceDetailDrawer` 等 | 保留 fallback（blob 错误对用户无可读信息） |

**新增上传组件检查单**：受控列表空数组同步、错误走 handleError、测试覆盖
「移除清空 / 失败透传 / 成功路径」三态（参考
`views/billing/components/__tests__/VrSettlementCreateModal.upload.test.ts`）。

### 覆盖 `a-upload` 内部样式的 DOM 事实（2026-11-03 选择器误判校准）

直觉命名与真实 DOM 不符，写 `:deep()` 前必须浏览器 computed style 实测：

| 元素 | 真实 class | 易错写法 |
|---|---|---|
| 列表/触发器容器 | `.arco-upload-wrapper`（有宽度） | `.arco-upload`（是 **display:none 的隐藏 trigger**，设 width 无效） |
| 删除图标（text 类型） | `.arco-upload-icon-remove` | `.arco-upload-list-remove-icon`（picture 类型才叫这个，text 类型不存在） |
| ▶ 开始按钮 + 进度圈 | `.arco-upload-progress`（内含 `arco-upload-icon-start`） | 不存在 `.arco-upload-list-preview-icon`（text 类型无预览按钮） |

`auto-upload="false"` 场景下 `.arco-upload-progress`（进度圈 + ▶ 开始图标）对用户无意义，可直接隐藏。

### 把 Arco upload 操作按钮收进自定义容器的 flex 链要求

给 `.arco-upload-list-item` 做输入框外观后，删除按钮仍被挤出框外——只给最内层
`.arco-upload-list-item-name-text` 设 `flex:1; min-width:0` **不够**，`content`/`name`
两级容器默认 `min-width:auto` 不收缩。必须整链设置：

```css
:deep(.arco-upload-list-item-content),
:deep(.arco-upload-list-item-name),
:deep(.arco-upload-list-item-name-text) {
  flex: 1;
  min-width: 0;
}
```

另：元素截图形状贴近边框时有视觉误判，几何判定（`getBoundingClientRect` 对比）与整弹窗截图才是可靠证据。

### upload 文件条目输入框化的三个内置样式陷阱

`.arco-upload-list-item` 做成输入框外观时，Arco 内置样式会叠出丑陋层叠：

1. **`content` 自带灰底**：`.arco-upload-list-item-content` 内置
   `background-color: var(--color-fill-1)` + `padding: 8px 0 8px 12px`——
   在自定义边框内又叠一层「框中框灰条」。必须 `background-color: transparent; padding: 0`。
2. **无效 fallback 值**：`background: var(--fg) 0a` 这类写法——变量未定义
   （项目只有 `--primary`，无 `--fg`/`--accent`）时整个声明 invalid，静默变透明。
   自定义控件对齐 a-input 用 Arco token：背景 `var(--color-fill-2)`、
   hover 边框 `var(--primary)`（与 arco-theme.css 的 input 规则一致）。
3. **name-text 的 cursor:pointer**：Arco 内置给链接场景用，手动上传不可点击文件名，
   改 `cursor: default` 避免误导。

### `a-option` 的 value 不能用 `undefined` 表达「不限/全部」

用 `:value="undefined"` 做「全年/全部」选项时，Arco Select 无法把它和「未选择」区分：
显式点选后会把 **label 字符串** 回填给 v-model（得到 `"全年"` 而非 `undefined`），
请求随之变成 `?month=全年`，后端 `int("全年")` 直接 500（用户只看到全局错误页）。

```vue
<!-- Wrong -->
<a-option :value="undefined">全年</a-option>
<!-- Correct：哨兵值，提交前归一为「不传」 -->
<a-option :value="0">全年</a-option>
```

```ts
const selectedMonth = ref<number>(0) // 0 = 全年
filters.month = selectedMonth.value || undefined
```

验证方式：浏览器实测选中「全年」后请求 URL 不含 `month`；后端非法参数应返回 200/400 而非 500。

---

## 菜单与权限分组契约

侧边栏菜单、全局搜索（`navSections`）、角色权限弹窗分组共用一份事实源 `src/constants/systemMenu.ts`（`SYSTEM_MENU_GROUPS`）。新增/调整系统管理入口时只改这份常量，三处自动跟随；不要在 `AppSidebar.vue` 模板里再写一份硬编码（历史漂移就是这么产生的：搜索里缺「余额白名单」、`套餐方案` 与侧边栏 `包年套餐` 不同名）。

**权限的归属键是权限码命名空间前缀。** 后端 `permissions.module` 必须等于 `code.split(':')[0]`（唯一刻意例外：`sync_tasks:manage` 归 `system`，它是「数据与运维」系统页的运维操作），由 `backend/tests/unit/test_permission_drift.py::test_seed_permission_module_matches_code_prefix` 静态守护。历史缺陷是 `industry_types:manage` / `cooperation_statuses:manage` / `erp_systems:manage` / `balance_whitelist:manage` / `api_keys:manage` 的 module 被写成 `system`，使同一业务的 manage 与 import/export 码分裂成两张权限卡；数据层已由 alembic `c8d9e0f1a2b3` 归位（生产 `make db-migrate` 只跑 alembic 不跑 seed，故必须有迁移而非依赖 seed 同步）。前端 `SYSTEM_SUB_PREFIXES` 仍按 code 前缀判定，因为一张菜单卡要聚合多个业务 module（业务配置 = tags + industry_types + cooperation_statuses + erp_systems），同时对新码 module 未及时归位保持容错；新增系统域权限码时确认前缀能命中，否则会平铺进「数据与运维」。

**折叠态子菜单与展开态必须共用同一数据源。** 侧边栏的 6 个可折叠父级（结算管理、客户分析、系统管理 4 组）全部来自 `src/constants/navigation.ts` 的 `NAV_SECTIONS`（`kind: 'group'`），由 `AppSidebar.vue` 中唯一一处 `v-for` 模板同时渲染 `.subnav`（展开态）与 `.flyout`（折叠态），两者 `v-for` 同一份 `entry.children`。渲染点只有一处，「只做一半」在结构上已不可能。

历史缺陷：系统管理做过 flyout，结算管理与客户分析没做，折叠后 hover 完全没反应——根因是三套独立的子菜单实现。现在 `billingItems` / `analyticsItems` / `visibleItems` 均已删除，菜单数据只改 `NAV_SECTIONS`（系统管理 4 组仍委托 `SYSTEM_MENU_GROUPS`）。

`.side.collapsed .subnav` 是 `display: none !important`、`.nav-text` 隐藏、`toggleSubmenu` 直接 return，所以折叠态唯一入口就是 `.flyout`；任何新增的可折叠父级只要写进 `NAV_SECTIONS` 就自动获得两个入口。

`.nav-item-wrap` 是承载 `mouseenter/mouseleave` 的包裹层，必须同时包住 `.nav-parent` 与 `.flyout`；绑在 `.nav-parent` 上会让鼠标移入浮层时触发 `mouseleave`，浮层随即消失、按钮点不到。

样式前提：`.nav` 的 `overflow-y: auto` 会让 `overflow-x` 计算为 auto 并裁剪绝对定位浮层，折叠态必须放开为 `visible`（见 `AppSidebar.vue` 的 `shortcut:` 注释）。

验证动作：`AppSidebar.test.ts` 对所有父级断言「折叠态逐组 hover 出浮层、条目与 subnav 完全一致、移开消失」；手动改侧边栏后仍建议折叠后逐个父级 hover 一遍。

**菜单改动的落点**：普通入口或可折叠父级加在 `NAV_SECTIONS`（`src/constants/navigation.ts`）；系统管理的 4 个分组仍写 `SYSTEM_MENU_GROUPS`（`NAV_SECTIONS` 引用它）。父级高亮与路由自动展开由 `useAppLayout.ts` 的 `submenuForPath` 从 `NAV_SECTIONS` 自动派生，不需要再改第二处——`/system/invoice-logs` 这类「路由不归属所在菜单组」的特例也由子项声明位置决定（它声明在 billing.children，故高亮结算管理）。权限弹窗的卡片归属另在 `permissionGroups.ts`。
