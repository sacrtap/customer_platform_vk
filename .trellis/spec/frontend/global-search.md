# Global Search (Modules + Customers)

> Contract for the header global search: module lookup is client-side over the
> permission-filtered menu; customer lookup uses a dedicated lightweight endpoint.

## Sources of truth

| Concern | Source |
|---|---|
| Module entries | `useAppLayout().navSections` — already filtered by `hasPermission`; only leaf items with `to` are searchable |
| Customer results | `GET /api/v1/customers/search` |
| Customer detail route | `/customers/:id` (`requiresPermission: customers:view`) |

**Menu paths MUST match `router/index.ts`.** The sidebar may hard-code its own
paths, so a typo in `navSections` is invisible until something else navigates by
`to` (e.g. global search). Known fixed: `余额管理` → `/billing/balances`.

## Backend endpoint

`GET /api/v1/customers/search?keyword=<str>&limit=<int>`

- `@auth_required` + `@require_permission("customers:view")`.
- Empty/whitespace `keyword` returns `{"list": []}` without querying.
- `limit` defaults to 8, clamped to 1–20; invalid values fall back to 8.
- Applies `customer_scope_user_id(request)`: without `customers:view_all`, only
  customers where `manager_id` or `sales_manager_id` equals the current user.
- Matches `name ILIKE %kw%` OR `company_id::text ILIKE %kw%`.
- **Escapes `\`, `%`, `_`** and passes `escape="\\"`; otherwise a user typing
  `%` matches every customer.
- Order: exact name (case-insensitive) → name prefix → rest, then name, id.
- Returns only `{id, name, company_id}` — never reuse the list endpoint here; it
  computes health, package balance and 30-day usage per request.

## Frontend behavior

- `GlobalSearch.vue` lives in `AppHeader`; `/` focuses it unless focus is in an
  input/textarea/contenteditable.
- Empty query: first 8 accessible modules, no customer request.
- Non-empty query: module filter (label + parent label, prefix ranked first,
  max 5) + customer request with **300 ms debounce**.
- No `customers:view`: render `无客户查看权限，请联系管理员开通`, never call the API.
- Race guard: every query increments `requestSeq`; a response with a stale seq is
  dropped (both success and error paths).
- Keyboard: ↑/↓ over modules then customers; Enter runs the highlighted or first
  option; Esc/outside click closes.
- Selecting a result clears `query`, which re-triggers `watch(query)`; a
  `suppressNextOpen` flag prevents the panel from reopening after navigation.
- Highlight matching substrings via `<mark>` parts, never `v-html`.

## Verification

```bash
cd backend && .venv/bin/pytest tests/integration/test_customers_api.py -k search_customers -q
cd frontend && pnpm vitest run src/components/layout/__tests__/GlobalSearch.test.ts
cd frontend && pnpm type-check
```

## DOM contract (E2E selectors)

Source of truth: `frontend/src/components/layout/GlobalSearch.vue` +
`AppHeader.vue`. Keep E2E selectors in `tests/e2e/test_accessibility.spec.ts`,
`test_layout_shell.spec.ts`, `test_design_tokens.spec.ts`,
`test_responsive.spec.ts` in sync with this table.

**E2E 选择器统一入口**：`frontend/tests/e2e/test-helpers.ts` 的
`GLOBAL_SEARCH_SELECTORS`（`container` / `input` / `box` / `panel` / `header`）。
类名变化时只改该常量，spec 不再重复硬编码。容器 role/aria-label 契约由
`顶栏无障碍 @smoke`（K04）在 PR 门禁覆盖。

| Element | Selector | Notes |
|---|---|---|
| Search container | `.global-search` / `[role="search"]` | carries `aria-label="全局搜索"` |
| Input | `.global-search input` | `role="combobox"`, `/` focuses it |
| Rounded box | `.global-search .search-box` | `border-radius: 14px` |
| Panel | `.search-panel` | `role="listbox"`, visible when open |
| Mobile full width | `.header-search` | `flex-basis: 100%` at ≤640px (set in `AppHeader.vue`) |

Enter semantics: selects the highlighted or first option and navigates
(module route or `/customers/:id`). It no longer shows an Arco message — do not
assert `.arco-message-*` for Enter behavior.

[来源: 2026-12-07 — 定时 Full E2E 8 例因 `.search` 旧类名失败；见
`e2e-testing.md` 的「顶栏组件重构后选择器漂移」]
