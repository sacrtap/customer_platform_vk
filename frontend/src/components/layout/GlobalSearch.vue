<template>
  <div ref="rootRef" class="global-search" role="search" aria-label="全局搜索">
    <div class="search-box">
      <svg
        aria-hidden="true"
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        viewBox="0 0 24 24"
      >
        <path
          stroke-linecap="round"
          stroke-linejoin="round"
          d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
        />
      </svg>
      <input
        ref="inputRef"
        v-model="query"
        type="text"
        placeholder="搜索功能模块或客户名称"
        role="combobox"
        aria-autocomplete="list"
        :aria-expanded="open"
        @focus="open = true"
        @keydown.down.prevent="moveHighlight(1)"
        @keydown.up.prevent="moveHighlight(-1)"
        @keydown.enter.prevent="handleEnter"
        @keydown.esc="closeDropdown"
      />
      <span v-if="loadingCustomers" class="search-loading">搜索中…</span>
    </div>

    <div v-if="open" class="search-panel" role="listbox">
      <div class="panel-group-title">功能模块</div>
      <div v-if="moduleResults.length === 0" class="panel-empty">无匹配功能模块</div>
      <button
        v-for="(item, idx) in moduleResults"
        :key="item.key"
        type="button"
        class="panel-item"
        role="option"
        :class="{ active: highlightIndex === idx }"
        :aria-selected="highlightIndex === idx"
        @mousedown.prevent="selectModule(item)"
        @mouseenter="highlightIndex = idx"
      >
        <span class="item-label">
          <span v-if="item.parentLabel" class="item-path">
            <template
              v-for="(part, partIdx) in highlightParts(item.parentLabel, query)"
              :key="partIdx"
            >
              <mark v-if="part.match">{{ part.text }}</mark>
              <template v-else>{{ part.text }}</template>
            </template>
            <span class="path-sep"> / </span>
          </span>
          <template v-for="(part, partIdx) in highlightParts(item.label, query)" :key="partIdx">
            <mark v-if="part.match">{{ part.text }}</mark>
            <template v-else>{{ part.text }}</template>
          </template>
        </span>
      </button>

      <template v-if="showCustomerGroup">
        <div class="panel-group-title">客户</div>
        <div v-if="!canViewCustomers" class="panel-empty">无客户查看权限，请联系管理员开通</div>
        <div v-else-if="customerError" class="panel-empty">搜索失败，请重试</div>
        <div v-else-if="customerResults.length === 0" class="panel-empty">无匹配客户</div>
        <button
          v-for="(item, idx) in customerResults"
          :key="`customer-${item.id}`"
          type="button"
          class="panel-item"
          role="option"
          :class="{ active: highlightIndex === moduleResults.length + idx }"
          :aria-selected="highlightIndex === moduleResults.length + idx"
          @mousedown.prevent="selectCustomer(item)"
          @mouseenter="highlightIndex = moduleResults.length + idx"
        >
          <span class="item-label">
            <template v-for="(part, partIdx) in highlightParts(item.name, query)" :key="partIdx">
              <mark v-if="part.match">{{ part.text }}</mark>
              <template v-else>{{ part.text }}</template>
            </template>
          </span>
          <span class="item-meta">#{{ item.company_id }}</span>
        </button>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useAppLayout } from '@/composables/useAppLayout'
import { searchCustomers, type CustomerSearchItem } from '@/api/customers'

interface ModuleEntry {
  key: string
  label: string
  parentLabel?: string
  to: string
}

type SearchOption = { type: 'module'; to: string } | { type: 'customer'; id: number }

const router = useRouter()
const { navSections, can } = useAppLayout()

const rootRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLInputElement | null>(null)
const query = ref('')
const open = ref(false)
const highlightIndex = ref(-1)

const canViewCustomers = computed(() => can('customers:view'))
const showCustomerGroup = computed(() => query.value.trim().length > 0)

// ─── 模块搜索（纯前端，数据源已按权限过滤） ───────────────────────
const moduleEntries = computed<ModuleEntry[]>(() => {
  const entries: ModuleEntry[] = []
  for (const section of navSections.value) {
    for (const item of section.items) {
      if (item.to) {
        entries.push({ key: item.key, label: item.label, to: item.to })
      }
      for (const child of item.children ?? []) {
        if (child.to) {
          entries.push({
            key: child.key,
            label: child.label,
            parentLabel: item.label,
            to: child.to,
          })
        }
      }
    }
  }
  return entries
})

function matchRank(entry: ModuleEntry, keyword: string): number {
  const label = entry.label.toLowerCase()
  const parent = (entry.parentLabel ?? '').toLowerCase()
  if (label.startsWith(keyword)) return 0
  if (label.includes(keyword)) return 1
  if (parent.includes(keyword)) return 2
  return 3
}

const moduleResults = computed<ModuleEntry[]>(() => {
  const keyword = query.value.trim().toLowerCase()
  if (!keyword) return moduleEntries.value.slice(0, 8)
  return moduleEntries.value
    .filter((entry) => matchRank(entry, keyword) < 3)
    .sort((a, b) => matchRank(a, keyword) - matchRank(b, keyword))
    .slice(0, 5)
})

// ─── 客户搜索（服务端轻量接口 + 防抖 + 竞态守卫） ─────────────────
const customerResults = ref<CustomerSearchItem[]>([])
const customerError = ref(false)
const loadingCustomers = ref(false)
let debounceTimer: ReturnType<typeof setTimeout> | null = null
let requestSeq = 0
// 选中结果后会先清空 query；watch 默认会重新打开面板，这里抑制这一次重开
let suppressNextOpen = false

watch(query, (value) => {
  highlightIndex.value = -1
  if (suppressNextOpen) {
    suppressNextOpen = false
    open.value = false
  } else {
    open.value = true
  }
  if (debounceTimer) clearTimeout(debounceTimer)

  const keyword = value.trim()
  requestSeq += 1
  if (!keyword) {
    customerResults.value = []
    customerError.value = false
    loadingCustomers.value = false
    return
  }
  if (!canViewCustomers.value) {
    customerResults.value = []
    customerError.value = false
    loadingCustomers.value = false
    return
  }

  const seq = requestSeq
  loadingCustomers.value = true
  debounceTimer = setTimeout(() => {
    if (seq !== requestSeq) return
    void fetchCustomers(keyword, seq)
  }, 300)
})

async function fetchCustomers(keyword: string, seq: number) {
  try {
    const res = await searchCustomers(keyword, 8)
    if (seq !== requestSeq) return
    customerResults.value = res.data?.list ?? []
    customerError.value = false
  } catch {
    if (seq !== requestSeq) return
    customerResults.value = []
    customerError.value = true
  } finally {
    if (seq === requestSeq) loadingCustomers.value = false
  }
}

// ─── 键盘导航 ────────────────────────────────────────────────────
const flatOptions = computed<SearchOption[]>(() => {
  const options: SearchOption[] = moduleResults.value.map((item) => ({
    type: 'module',
    to: item.to,
  }))
  if (canViewCustomers.value && !customerError.value) {
    options.push(
      ...customerResults.value.map((item): SearchOption => ({ type: 'customer', id: item.id }))
    )
  }
  return options
})

function moveHighlight(direction: number) {
  const length = flatOptions.value.length
  if (!length) return
  if (highlightIndex.value === -1) {
    highlightIndex.value = direction > 0 ? 0 : length - 1
    return
  }
  highlightIndex.value = (highlightIndex.value + direction + length) % length
}

function handleEnter() {
  const target = flatOptions.value[highlightIndex.value] ?? flatOptions.value[0]
  if (!target) return
  if (target.type === 'module') navigate(target.to)
  else navigate(`/customers/${target.id}`)
}

// ─── 选择与关闭 ──────────────────────────────────────────────────
function navigate(to: string) {
  suppressNextOpen = true
  query.value = ''
  open.value = false
  highlightIndex.value = -1
  void router.push(to)
}

function selectModule(item: ModuleEntry) {
  navigate(item.to)
}

function selectCustomer(item: CustomerSearchItem) {
  navigate(`/customers/${item.id}`)
}

function closeDropdown() {
  open.value = false
}

function handleClickOutside(event: MouseEvent) {
  if (rootRef.value && !rootRef.value.contains(event.target as Node)) open.value = false
}

// ─── 快捷键与高亮 ────────────────────────────────────────────────
function handleGlobalKeydown(event: KeyboardEvent) {
  if (event.key !== '/') return
  const active = document.activeElement as HTMLElement | null
  if (
    active &&
    (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable)
  ) {
    return
  }
  event.preventDefault()
  inputRef.value?.focus()
}

interface HighlightPart {
  text: string
  match: boolean
}

function highlightParts(text: string, rawKeyword: string): HighlightPart[] {
  const keyword = rawKeyword.trim()
  if (!keyword) return [{ text, match: false }]
  const index = text.toLowerCase().indexOf(keyword.toLowerCase())
  if (index === -1) return [{ text, match: false }]
  return [
    { text: text.slice(0, index), match: false },
    { text: text.slice(index, index + keyword.length), match: true },
    { text: text.slice(index + keyword.length), match: false },
  ].filter((part) => part.text.length > 0)
}

onMounted(() => {
  document.addEventListener('click', handleClickOutside)
  document.addEventListener('keydown', handleGlobalKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', handleClickOutside)
  document.removeEventListener('keydown', handleGlobalKeydown)
  if (debounceTimer) clearTimeout(debounceTimer)
})
</script>

<style scoped>
.global-search {
  position: relative;
  width: 100%;
}

.search-box {
  display: flex;
  align-items: center;
  gap: 10px;
  background: white;
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 10px 12px;
  box-shadow: 0 4px 14px rgba(15, 23, 42, 0.04);
  color: var(--muted);
}

.search-box:focus-within {
  border-color: var(--primary);
  box-shadow: 0 0 0 3px rgba(29, 78, 216, 0.1);
}

.search-box input {
  border: 0;
  outline: 0;
  width: 100%;
  min-width: 0;
  font: inherit;
  color: var(--ink);
  background: transparent;
}

.search-box input::placeholder {
  color: var(--muted);
}

.search-loading {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--muted);
}

.search-panel {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  right: 0;
  z-index: 30;
  max-height: 420px;
  overflow-y: auto;
  background: white;
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.12);
  padding: 6px;
}

.panel-group-title {
  padding: 8px 10px 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
}

.panel-empty {
  padding: 8px 10px;
  font-size: 12px;
  color: var(--muted);
}

.panel-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 9px 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.panel-item.active,
.panel-item:hover {
  background: var(--bg);
}

.item-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.item-path {
  color: var(--muted);
  font-size: 12px;
}

.path-sep {
  color: var(--muted);
}

.item-meta {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--muted);
}

mark {
  background: transparent;
  color: var(--primary);
  font-weight: 600;
}
</style>
