<template>
  <div class="invoice-page">
    <!-- PageHeader -->
    <PageHeader eyebrow="Billing" title="结算单管理" subtitle="结算单列表、详情查看与状态流转">
      <template #actions>
        <button v-if="can('billing:invoice_import')" class="btn" @click="importModalVisible = true">
          导入
        </button>
        <button
          v-if="can('billing:invoice_export')"
          class="btn"
          :disabled="exporting"
          @click="handleExport"
        >
          {{ exporting ? '导出中...' : '导出' }}
        </button>
        <button
          v-if="can('billing:detail_status_view')"
          class="btn"
          @click="detailStatusVisible = true"
        >
          明细生成状态
        </button>
        <button
          v-if="can('billing:invoice_generate')"
          class="btn primary"
          @click="generateModalVisible = true"
        >
          生成结算单
        </button>
      </template>
    </PageHeader>

    <!-- 筛选 + 表格 在同一卡片内 -->
    <div class="card pad main-card">
      <!-- 筛选器 -->
      <InvoiceFilters v-model:filters="filters" @search="handleSearch" @reset="handleReset" />

      <!-- 批量操作工具栏（跨页保留选中） -->
      <div v-if="hasSelected" class="batch-toolbar">
        <span class="batch-info">已选择 {{ selectedInvoiceIds.length }} 项</span>
        <div class="batch-actions">
          <button
            v-if="can('billing:invoice_submit')"
            class="btn btn-primary-sm"
            :disabled="batchLoading"
            @click="onBatchSubmit"
          >
            批量提交
          </button>
          <button
            v-if="can('billing:invoice_submit')"
            class="btn btn-primary-sm"
            :disabled="batchLoading"
            @click="onBatchCancel"
          >
            批量取消
          </button>
          <button
            v-if="can('billing:delete')"
            class="btn btn-danger-sm"
            :disabled="batchLoading"
            @click="onBatchDelete"
          >
            批量删除
          </button>
          <button
            v-if="can('billing:view')"
            class="btn btn-sm"
            :disabled="batchLoading"
            @click="onBatchDownloadDetail"
          >
            批量下载明细
          </button>
          <button class="btn btn-sm" @click="clearSelection">取消选择</button>
        </div>
      </div>

      <!-- 表格：宽度按内容自适应（操作列随按钮组变化），固定 scroll.x 会挤压按钮折行 -->
      <DataTable
        :columns="tableColumns"
        :data="invoices as unknown as Record<string, unknown>[]"
        :loading="loading"
        :pagination="paginationConfig"
        :row-key="'id'"
        :row-selection="rowSelectionConfig"
        :row-class="'row-clickable'"
        :scroll="{ x: 'max-content' }"
        :storage-key="STORAGE_KEY"
        @page-change="onPageChange"
        @page-size-change="onPageSizeChange"
        @sorter-change="onSorterChange"
        @row-click="onRowClick"
        @select="onRowSelect"
        @select-all="onSelectAll"
      >
        <template #invoice_no="{ record }">
          <span class="invoice-no">{{ (record as Invoice).invoice_no }}</span>
        </template>

        <template #customer="{ record }">
          <span class="cust-name">{{
            (record as Invoice).customer_name || `#${(record as Invoice).customer_id}`
          }}</span>
        </template>

        <template #customer_sales_manager_name="{ record }">
          <span>{{ (record as Invoice).customer_sales_manager_name || '-' }}</span>
        </template>

        <template #pending_approver="{ record }">
          <span
            class="pending-approver"
            :class="{ 'has-warning': pendingApproverWarning(record as Invoice) }"
            :title="pendingApproverWarning(record as Invoice) || undefined"
          >
            {{ pendingApproverText(record as Invoice) }}
            <span v-if="pendingApproverWarning(record as Invoice)" class="warning-mark">!</span>
          </span>
        </template>

        <template #period="{ record }">
          <span class="cell-nowrap"
            >{{ formatDate((record as Invoice).period_start) }} ~
            {{ formatDate((record as Invoice).period_end) }}</span
          >
        </template>

        <template #total_amount="{ record }">
          <span class="amount">{{ formatCurrency((record as Invoice).total_amount) }}</span>
        </template>

        <template #discount_amount="{ record }">
          <span
            v-if="(record as Invoice).discount_amount && (record as Invoice).discount_amount !== 0"
            :class="[
              'amount',
              ((record as Invoice).discount_amount ?? 0) > 0 ? 'text-danger' : 'text-success',
            ]"
          >
            {{ ((record as Invoice).discount_amount ?? 0) > 0 ? '-' : '+'
            }}{{ formatCurrency(Math.abs((record as Invoice).discount_amount!)) }}
          </span>
          <span v-else class="subtle">-</span>
        </template>

        <template #final_amount="{ record }">
          <span class="amount-final">{{ formatCurrency((record as Invoice).final_amount) }}</span>
        </template>

        <template #detail_file="{ record }">
          <span v-if="(record as Invoice).detail_file_status === 'completed'" title="明细文件已生成"
            >📄</span
          >
          <span
            v-else-if="(record as Invoice).detail_file_status === 'generating'"
            title="生成中..."
            class="subtle cell-nowrap"
            >⏳ 生成中</span
          >
          <template v-else-if="(record as Invoice).detail_file_status === 'failed'">
            <span title="生成失败" class="text-danger">❌</span>
            <button
              v-if="can('billing:detail_regenerate')"
              class="btn btn-primary-sm batch-toolbar-btn"
              @click.stop="handleRegenerateDetail((record as Invoice).id)"
            >
              重新生成
            </button>
          </template>
          <template v-else-if="(record as Invoice).detail_file_status === 'pending'">
            <span title="待生成" class="subtle">⏳</span>
            <button
              v-if="can('billing:detail_regenerate')"
              class="btn btn-primary-sm batch-toolbar-btn"
              @click.stop="handleRegenerateDetail((record as Invoice).id)"
            >
              重新生成
            </button>
          </template>
          <span v-else class="subtle">-</span>
        </template>

        <template #status="{ record }">
          <InvoiceStatusBadge :status="(record as Invoice).status" />
        </template>

        <template #created_at="{ record }">
          <span class="cell-nowrap">{{ formatDateTime((record as Invoice).created_at) }}</span>
        </template>

        <template #action="{ record }">
          <button
            v-if="can('billing:invoice_submit') && (record as Invoice).status === 'draft'"
            class="btn btn-primary-sm"
            style="padding: 4px 10px; font-size: 12px"
            @click.stop="openSubmitModal(record as Invoice)"
          >
            提交
          </button>
          <button
            v-if="can('billing:ops_approve') && (record as Invoice).status === 'pending_ops'"
            class="btn btn-primary-sm"
            :style="{
              padding: '4px 10px',
              fontSize: '12px',
              marginLeft: '4px',
              opacity: canConfirmOps(record as Invoice) ? 1 : 0.5,
              cursor: canConfirmOps(record as Invoice) ? 'pointer' : 'not-allowed',
            }"
            :disabled="!canConfirmOps(record as Invoice)"
            :title="canConfirmOps(record as Invoice) ? '' : opsDisabledTip(record as Invoice)"
            @click.stop="
              canConfirmOps(record as Invoice) &&
              handleSingleAction(record as Invoice, 'confirm-ops')
            "
          >
            运营确认
          </button>
          <button
            v-if="
              can('billing:ops_approve') &&
              (record as Invoice).status === 'pending_ops' &&
              canConfirmOps(record as Invoice)
            "
            class="btn"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            @click.stop="handleSingleAction(record as Invoice, 'rollback')"
          >
            回退
          </button>
          <button
            v-if="can('billing:sales_approve') && (record as Invoice).status === 'pending_sales'"
            class="btn btn-primary-sm"
            :style="{
              padding: '4px 10px',
              fontSize: '12px',
              marginLeft: '4px',
              opacity: canConfirmSales(record as Invoice) ? 1 : 0.5,
              cursor: canConfirmSales(record as Invoice) ? 'pointer' : 'not-allowed',
            }"
            :disabled="!canConfirmSales(record as Invoice)"
            :title="canConfirmSales(record as Invoice) ? '' : salesDisabledTip(record as Invoice)"
            @click.stop="
              canConfirmSales(record as Invoice) &&
              handleSingleAction(record as Invoice, 'confirm-sales')
            "
          >
            销售确认
          </button>
          <button
            v-if="
              can('billing:sales_approve') &&
              (record as Invoice).status === 'pending_sales' &&
              canConfirmSales(record as Invoice)
            "
            class="btn"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            @click.stop="handleSingleAction(record as Invoice, 'rollback')"
          >
            回退
          </button>
          <button
            v-if="
              can('billing:discount_approve') &&
              (record as Invoice).status === 'pending_discount_approval'
            "
            class="btn btn-primary-sm"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            @click.stop="handleSingleAction(record as Invoice, 'approve-discount')"
          >
            审批通过
          </button>
          <button
            v-if="can('billing:confirm') && (record as Invoice).status === 'pending_customer'"
            class="btn btn-primary-sm"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            @click.stop="handleSingleAction(record as Invoice, 'confirm')"
          >
            客户确认
          </button>
          <button
            v-if="can('billing:confirm') && (record as Invoice).status === 'pending_customer'"
            class="btn"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            @click.stop="handleSingleAction(record as Invoice, 'rollback')"
          >
            回退
          </button>
          <button
            v-if="can('billing:confirm') && (record as Invoice).status === 'customer_confirmed'"
            class="btn btn-primary-sm"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            :disabled="retryingId === (record as Invoice).id"
            @click.stop="handleSingleAction(record as Invoice, 'retry-deduction')"
          >
            {{ retryingId === (record as Invoice).id ? '扣款中...' : '重试扣款' }}
          </button>
          <button
            v-if="
              can('billing:invoice_submit') &&
              [
                'draft',
                'pending_ops',
                'pending_sales',
                'pending_discount_approval',
                'pending_customer',
              ].includes((record as Invoice).status)
            "
            class="btn"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            @click.stop="handleSingleAction(record as Invoice, 'cancel')"
          >
            取消
          </button>
          <button
            v-if="can('billing:delete') && (record as Invoice).status === 'draft'"
            class="btn btn-danger"
            style="padding: 4px 10px; font-size: 12px; margin-left: 4px"
            @click.stop="handleSingleAction(record as Invoice, 'delete')"
          >
            删除
          </button>
        </template>
      </DataTable>
    </div>

    <!-- 结算单详情抽屉 -->
    <InvoiceDetailDrawer
      v-model:visible="drawerVisible"
      :invoice="currentDetail"
      :retrying="retryingId === currentDetail?.id"
      @go-customer="goToCustomer"
      @submit="openSubmitModal(currentDetail!)"
      @edit-discount="openDiscountEditModal(currentDetail!)"
      @remove-discount="handleRemoveDiscount(currentDetail!)"
      @confirm-ops="handleSingleAction(currentDetail!, 'confirm-ops')"
      @confirm-sales="handleSingleAction(currentDetail!, 'confirm-sales')"
      @rollback="handleSingleAction(currentDetail!, 'rollback')"
      @approve-discount="handleSingleAction(currentDetail!, 'approve-discount')"
      @reject-discount="handleSingleAction(currentDetail!, 'reject-discount')"
      @confirm="handleSingleAction(currentDetail!, 'confirm')"
      @retry-deduction="handleSingleAction(currentDetail!, 'retry-deduction')"
      @cancel="handleSingleAction(currentDetail!, 'cancel')"
      @regenerate-detail="handleRegenerateDetail"
      @update-settlement-account="handleUpdateSettlementAccount"
    />
    <!-- 生成结算单弹窗 -->
    <GenerateInvoiceModal v-model:visible="generateModalVisible" @success="handleGenerateSuccess" />
    <!-- 提交结算单弹窗 -->
    <SubmitModal
      v-model:visible="submitModalVisible"
      :invoice-id="selectedInvoiceId"
      :invoice="submitTarget"
      @success="handleSubmitSuccess"
    />
    <!-- 修改减免弹窗 -->
    <DiscountEditModal
      v-model:visible="discountEditVisible"
      :invoice-id="selectedInvoiceId"
      :current-discount="currentDetail?.discount_amount"
      :current-reason="currentDetail?.discount_reason"
      :current-attachment="currentDetail?.discount_attachment"
      @success="handleDiscountEditSuccess"
    />
    <!-- 减免审批弹窗（通过可选理由 / 驳回必填理由） -->
    <DiscountApprovalModal
      v-model:visible="approvalModalVisible"
      :invoice-id="approvalInvoiceId"
      :mode="approvalMode"
      @success="handleApprovalSuccess"
    />
    <!-- 回退弹窗（审批节点回退至上一步，理由必填） -->
    <RollbackModal
      v-model:visible="rollbackModalVisible"
      :loading="rollbackSubmitting"
      title="回退至上一步审核"
      @submit="handleRollbackSubmit"
    />
    <!-- 导入弹窗 -->
    <ImportModal
      v-model:visible="importModalVisible"
      title="批量导入结算单"
      :import-api="importInvoices"
      :template-api="downloadInvoiceTemplate"
      template-file-name="结算单导入模板.xlsx"
      @success="loadInvoices"
    />

    <!-- 明细文件生成状态抽屉 -->
    <DetailGenStatusDrawer v-model:visible="detailStatusVisible" @regenerated="loadInvoices" />

    <!-- 批量下载明细文件弹窗 -->
    <BatchDownloadDetailModal v-model:visible="batchDownloadVisible" :ids="selectedInvoiceIds" />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { Modal } from '@arco-design/web-vue'
import PageHeader from '@/components/PageHeader.vue'
import DataTable, { type DataTableColumn } from '@/components/DataTable.vue'
import { useUserStore } from '@/stores/user'
import { useInvoice } from '@/composables/useInvoice'
import { useExportAction } from '@/composables/useExportAction'
import { formatCurrency, formatDate, formatDateTime } from '@/utils/formatters'
import {
  type Invoice,
  exportInvoices,
  importInvoices,
  downloadInvoiceTemplate,
  regenerateInvoiceDetail,
} from '@/api/billing'
import InvoiceFilters from './components/InvoiceFilters.vue'
import ImportModal from './components/ImportModal.vue'
import InvoiceDetailDrawer from './components/InvoiceDetailDrawer.vue'
import DetailGenStatusDrawer from './components/DetailGenStatusDrawer.vue'
import BatchDownloadDetailModal from './components/BatchDownloadDetailModal.vue'
import GenerateInvoiceModal from './components/GenerateInvoiceModal.vue'
import SubmitModal from './components/SubmitModal.vue'
import DiscountEditModal from './components/DiscountEditModal.vue'
import DiscountApprovalModal from './components/DiscountApprovalModal.vue'
import RollbackModal from './components/RollbackModal.vue'
import InvoiceStatusBadge from '@/components/invoice/InvoiceStatusBadge.vue'

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()
const can = (p: string) => userStore.hasPermission(p)

// ===== 当前节点待审批人（后端按客户当前运营/销售实时解析，无快照）=====
// 变更客户经理后刷新列表即显示新负责人；角色节点用短文案，避免 132px 列宽截断。
const ROLE_APPROVER_LABELS: Record<string, string> = {
  减免审批: '减免审批（角色）',
}

const pendingApproverText = (record: Invoice): string => {
  const approver = record.pending_approver
  if (!approver || approver.assignee_type === 'none') return '-'
  if (approver.assignee_type === 'permission_role') {
    return ROLE_APPROVER_LABELS[approver.label] || approver.label
  }
  return (
    approver.user_name || (approver.assignee_type === 'customer_ops' ? '未指定运营' : '未指定销售')
  )
}

const pendingApproverWarning = (record: Invoice): string => record.pending_approver?.warning || ''

// ===== 经理身份校验（用于列表快捷按钮禁用判断）=====
// 超级管理员若非该客户指定经理，同样不可操作（与后端校验保持一致）
const currentUserId = computed(() => userStore.userInfo?.id)

// 是否可点击「运营经理确认」
const canConfirmOps = (record: Invoice) => {
  return currentUserId.value === record.customer_manager_id
}
// 是否可点击「销售经理确认」
const canConfirmSales = (record: Invoice) => {
  return currentUserId.value === record.customer_sales_manager_id
}
// 禁用时的提示文案
const opsDisabledTip = (record: Invoice) =>
  !record.customer_manager_id
    ? '该客户尚未指定运营经理，无法确认'
    : '您不是该客户指定的运营经理，无法确认'
const salesDisabledTip = (record: Invoice) =>
  !record.customer_sales_manager_id
    ? '该客户尚未指定销售经理，无法确认'
    : '您不是该客户指定的销售经理，无法确认'

const {
  loading,
  invoices,
  total,
  currentDetail,
  filters,
  pagination,
  loadInvoices,
  handlePageChange,
  handlePageSizeChange,
  handleSortChange,
  handleSearch,
  handleReset,
  fetchDetail,
  startPolling,
  doSubmit,
  doConfirm,
  doConfirmOps,
  doConfirmSales,
  doRollback,
  doRetryDeduction,
  doCancel,
  doDelete,
  doRemoveDiscount,
  doUpdateSettlementAccount,
  selectedInvoiceIds,
  hasSelected,
  handleBatchSelect,
  handleBatchSelectAll,
  clearSelection,
  doBatchSubmit,
  doBatchCancel,
  doBatchDelete,
} = useInvoice()

const drawerVisible = ref(false)
const detailStatusVisible = ref(false)
const batchDownloadVisible = ref(false)
const generateModalVisible = ref(false)
const importModalVisible = ref(false)
const submitModalVisible = ref(false)
const submitTarget = ref<Invoice | null>(null)
const discountEditVisible = ref(false)
const selectedInvoiceId = ref<number>(0)
const retryingId = ref<number | null>(null)
// 批量操作进行中（提交/取消/删除共用，任一进行中即禁用全部批量按钮）
const batchLoading = ref(false)

// --- 列定义（含操作列固定右侧） ---
const STORAGE_KEY = 'invoices_table_columns'

interface ColumnDef {
  key: string
  title: string
  width?: number
  align?: 'left' | 'center' | 'right'
  sortable?: boolean
  ellipsis?: boolean
  tooltip?: boolean
}

const columnDefs: ColumnDef[] = [
  { key: 'invoice_no', title: '结算单号', width: 214, sortable: true },
  { key: 'customer', title: '客户', width: 180, ellipsis: true, tooltip: true },
  {
    key: 'customer_sales_manager_name',
    title: '销售经理',
    width: 90,
    ellipsis: true,
    tooltip: true,
  },
  // 当前节点待审批人：与 VR 结算单同口径（后端按客户当前负责人实时解析）
  { key: 'pending_approver', title: '当前审批人', width: 132, ellipsis: true, tooltip: true },
  { key: 'period', title: '周期', width: 190 },
  { key: 'total_amount', title: '总金额', width: 104, align: 'right', sortable: true },
  { key: 'discount_amount', title: '减免金额', width: 76, align: 'right' },
  { key: 'final_amount', title: '最终结算金额', width: 110, align: 'right', sortable: true },
  { key: 'detail_file', title: '文件', width: 108, align: 'center' },
  // 状态列宽按最长文案「待运营经理确认」预留：tag 实测 110px + 单元格左右 padding 20px
  { key: 'status', title: '状态', width: 136 },
  { key: 'created_at', title: '创建时间', width: 158, sortable: true },
]

const tableColumns = computed<DataTableColumn[]>(() => [
  ...columnDefs.map((col) => ({
    key: col.key,
    title: col.title,
    width: col.width,
    align: col.align,
    ellipsis: col.ellipsis,
    tooltip: col.tooltip,
    sortable: col.sortable
      ? { sortDirections: ['ascend', 'descend'] as ('ascend' | 'descend')[] }
      : undefined,
  })),
  // 操作列不设 width：由按钮组内容自适应（配合 scroll.x='max-content'），避免按钮折行
  { key: 'action', title: '操作', slotName: 'action', fixed: 'right' as const },
])

// --- 分页配置：透传给 a-table 内置分页 ---
const paginationConfig = computed(() => ({
  current: pagination.current,
  pageSize: pagination.pageSize,
  total: total.value,
  showTotal: true,
  showPageSize: true,
  showJumper: true,
  pageSizeOptions: [10, 20, 50, 100],
}))

// --- 排序：a-table 三态；清除时 emit 空字符串以便 useInvoice 清除排序状态 ---
// 方向词表 ascend/descend → asc/desc 必须在此转换：直接透传 'descend' 会被
// useInvoice.backendSortOrder() 兜底成 'asc'，导致降序点击后实际返回升序
// （2026-11-01 修复，与 BalanceTable.vue 同一缺陷模式）。
const onSorterChange = (dataIndex: string, direction: string) => {
  const order = direction === 'ascend' ? 'asc' : direction === 'descend' ? 'desc' : ''
  handleSortChange(order ? dataIndex : '', order)
}

// --- 分页 ---
const onPageChange = (page: number) => {
  handlePageChange(page)
}

const onPageSizeChange = (size: number) => {
  handlePageSizeChange(size)
}

// --- 多选（跨页保留选中） ---
const rowSelectionConfig = computed(() => ({
  type: 'checkbox' as const,
  showCheckedAll: true,
  onlyCurrent: false,
  selectedRowKeys: selectedInvoiceIds.value,
}))

const onRowSelect = (rowKeys: unknown[], _rowKey: unknown, record: unknown) => {
  // arco select 回调签名：(rowKeys, rowKey, record)；转为原 (checked, id)
  const id = (record as Invoice).id
  handleBatchSelect((rowKeys as number[]).includes(id), id)
}

const onSelectAll = (checked: boolean) => {
  handleBatchSelectAll(checked, invoices.value)
}

// --- 行点击进详情（原 <tr @click>） ---
const onRowClick = (record: unknown) => {
  viewInvoice(record as Invoice)
}

const onBatchSubmit = () => {
  Modal.confirm({
    title: '确认批量提交',
    content: `确定要提交所选的 ${selectedInvoiceIds.value.length} 个结算单吗？非草稿状态的结算单将被跳过。`,
    onOk: async () => {
      batchLoading.value = true
      try {
        await doBatchSubmit()
      } catch {
        // 错误消息已由 useInvoice 处理
      } finally {
        batchLoading.value = false
      }
    },
  })
}

const onBatchCancel = () => {
  Modal.confirm({
    title: '确认批量取消',
    content: `确定要取消所选的 ${selectedInvoiceIds.value.length} 个结算单吗？不可取消的状态将被跳过。`,
    onOk: async () => {
      batchLoading.value = true
      try {
        await doBatchCancel()
      } catch {
        // 错误消息已由 useInvoice 处理
      } finally {
        batchLoading.value = false
      }
    },
  })
}

const onBatchDelete = () => {
  Modal.confirm({
    title: '确认批量删除',
    content: `确定要删除所选的 ${selectedInvoiceIds.value.length} 个结算单吗？此操作不可恢复。`,
    onOk: async () => {
      batchLoading.value = true
      try {
        await doBatchDelete()
      } catch {
        // 错误消息已由 useInvoice 处理
      }
    },
  })
}

const onBatchDownloadDetail = () => {
  batchDownloadVisible.value = true
}

// --- 操作 ---
const viewInvoice = async (record: Invoice) => {
  selectedInvoiceId.value = record.id
  await fetchDetail(record.id)
  drawerVisible.value = true
  // 如果详情中文件处于生成中，启动轮询
  if (currentDetail.value?.detail_file_status === 'generating') {
    startPolling()
  }
}

const handleRegenerateDetail = async (id: number) => {
  // 重置状态为 pending 并触发异步生成（后端返回即已入队）
  await regenerateInvoiceDetail(id)
  // 刷新详情获取最新状态
  await fetchDetail(id)
  // 启动轮询
  startPolling()
  // 同时刷新列表
  loadInvoices()
}

// 修改结算单结算账户（代扣余额）；composable 内部已刷新详情与列表
const handleUpdateSettlementAccount = async (invoiceId: number, accountId: number | null) => {
  try {
    await doUpdateSettlementAccount(invoiceId, accountId)
  } catch {
    // 错误消息已由 axios 拦截器 / handleError 统一处理
  }
}

const goToCustomer = (id: number) => router.push(`/customers/${id}`)

const { exporting, run: runExport } = useExportAction({
  exportApi: exportInvoices,
  filename: () => {
    const monthPart = filters.period_month ? `_${filters.period_month}` : ''
    const statusPart = filters.status ? `_${filters.status}` : ''
    return `结算单${monthPart}${statusPart}_${new Date().toISOString().slice(0, 10)}.xlsx`
  },
})
const handleExport = () => {
  // 与列表同一筛选口径：导出必须是「当前筛选到的这批」，不能只带状态
  type ExportParams = NonNullable<Parameters<typeof exportInvoices>[0]>
  const params: ExportParams = {}
  if (filters.keyword) params.keyword = filters.keyword
  if (filters.status) params.status = filters.status
  if (filters.industry_type) params.industry_type = filters.industry_type
  if (filters.erp_system) params.erp_system = filters.erp_system
  if (filters.manager_id) params.manager_id = filters.manager_id
  if (filters.sales_manager_id) params.sales_manager_id = filters.sales_manager_id
  if (filters.period_month) params.period_month = filters.period_month
  return runExport(params)
}

const handleGenerateSuccess = () => {
  generateModalVisible.value = false
  loadInvoices()
}

const handleSubmitSuccess = async () => {
  submitModalVisible.value = false
  loadInvoices()
  // 如果详情抽屉打开，刷新详情数据
  if (drawerVisible.value && currentDetail.value) {
    await fetchDetail(currentDetail.value.id)
  }
}

const handleDiscountEditSuccess = async () => {
  discountEditVisible.value = false
  loadInvoices()
  if (drawerVisible.value && currentDetail.value) {
    await fetchDetail(currentDetail.value.id)
  }
}

const openDiscountEditModal = (record: Invoice) => {
  selectedInvoiceId.value = record.id
  discountEditVisible.value = true
}

const handleRemoveDiscount = (record: Invoice) => {
  Modal.confirm({
    title: '移除减免',
    content: '移除后减免金额与说明将清空。若该单正在减免审批中，移除将撤回申请并退回确认节点。',
    okButtonProps: { status: 'danger' },
    onOk: async () => {
      try {
        await doRemoveDiscount(record.id)
      } catch {
        // 错误消息已由 useInvoice 统一提示
      }
    },
  })
}

// ===== 减免审批弹窗 =====
const approvalModalVisible = ref(false)
const approvalMode = ref<'approve' | 'reject'>('approve')
const approvalInvoiceId = ref<number>(0)

const openApprovalModal = (record: Invoice, mode: 'approve' | 'reject') => {
  approvalMode.value = mode
  approvalInvoiceId.value = record.id
  approvalModalVisible.value = true
}

const handleApprovalSuccess = async () => {
  approvalModalVisible.value = false
  loadInvoices()
  if (drawerVisible.value && currentDetail.value) {
    await fetchDetail(currentDetail.value.id)
  }
}

// ===== 回退弹窗（各内部审批节点回退至上一步，理由必填） =====
const rollbackModalVisible = ref(false)
const rollbackTarget = ref<Invoice | null>(null)
const rollbackSubmitting = ref(false)

const openRollbackModal = (record: Invoice) => {
  rollbackTarget.value = record
  rollbackModalVisible.value = true
}

const handleRollbackSubmit = async (comment: string) => {
  if (!rollbackTarget.value) return
  rollbackSubmitting.value = true
  try {
    await doRollback(rollbackTarget.value.id, comment)
    rollbackModalVisible.value = false
    if (drawerVisible.value && rollbackTarget.value) {
      await fetchDetail(rollbackTarget.value.id)
    }
  } catch {
    // 错误消息已由 useInvoice 的 Message.error 统一处理
  } finally {
    rollbackSubmitting.value = false
  }
}

const openSubmitModal = (record: Invoice) => {
  selectedInvoiceId.value = record.id
  submitTarget.value = record
  submitModalVisible.value = true
}

const handleSingleAction = async (
  record: Invoice,
  action:
    | 'submit'
    | 'confirm-ops'
    | 'confirm-sales'
    | 'rollback'
    | 'approve-discount'
    | 'reject-discount'
    | 'confirm'
    | 'retry-deduction'
    | 'cancel'
    | 'delete'
) => {
  const refreshDetailIfOpen = async () => {
    // 如果抽屉打开，刷新详情以反映最新状态
    if (drawerVisible.value && record.id) {
      await fetchDetail(record.id)
    }
  }

  const actions: Record<string, () => Promise<void> | void> = {
    submit: async () => {
      await doSubmit(record.id)
      await refreshDetailIfOpen()
    },
    'confirm-ops': async () => {
      await doConfirmOps(record.id)
      await refreshDetailIfOpen()
    },
    'confirm-sales': async () => {
      await doConfirmSales(record.id)
      await refreshDetailIfOpen()
    },
    rollback: () => {
      openRollbackModal(record)
    },
    'approve-discount': () => {
      openApprovalModal(record, 'approve')
    },
    'reject-discount': () => {
      openApprovalModal(record, 'reject')
    },
    confirm: () => {
      // 包年段不扣余额：弹窗必须展示实扣金额，避免把 final_amount 误认为扣款额
      const deductible = record.deductible_amount
      const packageExcluded = record.package_excluded_amount ?? 0
      let content: string
      if (deductible == null) {
        content =
          '客户确认后将自动从余额扣减结算金额（包年段不计入扣款，实际扣减金额以结算单详情为准）。'
      } else if (deductible <= 0) {
        content =
          packageExcluded > 0
            ? `本单包年段 ${formatCurrency(packageExcluded)} 不扣余额，客户确认后直接完成结算，无需扣款。`
            : '本单应收金额为 0，客户确认后直接完成结算，无需扣款。'
      } else if (packageExcluded > 0) {
        content = `包年段 ${formatCurrency(packageExcluded)} 不扣余额，客户确认后将从余额扣减 ${formatCurrency(deductible)}。`
      } else {
        content = `客户确认后将自动从余额扣减 ${formatCurrency(deductible)}。`
      }
      Modal.confirm({
        title: '确认客户确认',
        content,
        onOk: async () => {
          await doConfirm(record.id)
          await refreshDetailIfOpen()
        },
      })
    },
    'retry-deduction': () => {
      const retryDeductible = record.deductible_amount
      const retryPackage = record.package_excluded_amount ?? 0
      const amountText =
        retryDeductible != null
          ? retryPackage > 0
            ? `本次将扣减 ${formatCurrency(retryDeductible)}（包年段 ${formatCurrency(retryPackage)} 不扣余额）`
            : `将扣除金额 ${formatCurrency(retryDeductible)}`
          : '将按结算单应扣金额扣除（包年段不计入扣款）'
      Modal.confirm({
        title: '确认重试扣款',
        content: `确定要对结算单「${record.invoice_no}」重新执行扣款吗？${amountText}。`,
        onOk: async () => {
          retryingId.value = record.id
          try {
            await doRetryDeduction(record.id)
            await refreshDetailIfOpen()
          } catch {
            // 错误消息已由 useInvoice 或 axios 拦截器处理
          } finally {
            retryingId.value = null
          }
        },
      })
    },
    cancel: () => {
      Modal.confirm({
        title: '确认取消',
        content: '确定要取消该结算单吗？',
        onOk: async () => {
          await doCancel(record.id)
          await refreshDetailIfOpen()
        },
      })
    },
    delete: () => {
      Modal.confirm({
        title: '确认删除',
        content: '确定要删除该结算单吗？此操作不可恢复。',
        onOk: async () => {
          await doDelete(record.id)
          if (drawerVisible.value) drawerVisible.value = false
        },
      })
    },
  }
  await Promise.resolve(actions[action]()).catch(() => {
    // 各 action 内部已有错误处理（useInvoice 的 Message.error 或此处 catch）
    // 此处 catch 防止未处理的 Promise 拒绝
  })
}

// 初始化
loadInvoices()

// 支持 URL query highlight 参数自动打开结算单详情
onMounted(async () => {
  const highlightId = route.query.highlight
  if (highlightId) {
    const id = Number(highlightId)
    if (id > 0) {
      selectedInvoiceId.value = id
      await fetchDetail(id)
      drawerVisible.value = true
    }
  }
})
</script>

<style scoped>
.invoice-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-width: 1440px;
  margin: 0 auto;
}

/* 覆盖 PageHeader 的 margin-bottom，使用 gap 控制间距 */
.invoice-page :deep(.page-header) {
  margin-bottom: 0;
}

/* 按钮样式 */
.btn {
  border: 1px solid var(--line);
  background: white;
  color: var(--ink);
  border-radius: 12px;
  padding: 9px 12px;
  cursor: pointer;
  font-weight: 700;
  transition:
    background 0.2s,
    border-color 0.2s,
    color 0.2s;
}
.btn:hover {
  border-color: #93c5fd;
  background: #eff6ff;
}
.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.btn.primary {
  background: linear-gradient(135deg, #1d4ed8, #2563eb);
  border-color: #1d4ed8;
  color: white;
  box-shadow: 0 8px 20px rgba(29, 78, 216, 0.25);
}
.btn.primary:hover {
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  border-color: #2563eb;
  transform: translateY(-1px);
  box-shadow: 0 12px 28px rgba(29, 78, 216, 0.35);
}
.btn.btn-primary-sm {
  background: var(--primary);
  border-color: var(--primary);
  color: white;
}
.btn.btn-primary-sm:hover {
  background: #1e40af;
}

/* 表格操作列与批量工具栏小按钮：对齐全站紧凑小按钮规范（4px 10px / 12px / 600 / 8px 圆角） */
.arco-table .btn,
.btn-sm,
.btn-primary-sm,
.btn-danger-sm {
  padding: 4px 10px;
  font-size: 12px;
  font-weight: 600;
  border-radius: 8px;
}
.btn.btn-danger {
  color: var(--red);
  border-color: #fecaca;
}
.btn.btn-danger:hover {
  background: #fef2f2;
  border-color: #fca5a5;
}

/* 批量操作工具栏 */
.batch-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  margin-bottom: 12px;
  border: 1px solid #bfdbfe;
  border-radius: 12px;
  background: #eff6ff;
}
.batch-toolbar .batch-info {
  font-size: 13px;
  font-weight: 700;
  color: var(--primary);
}
.batch-toolbar .batch-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.batch-toolbar .btn-danger-sm {
  color: var(--red);
  border-color: #fecaca;
}
.batch-toolbar .btn-danger-sm:hover {
  background: #fef2f2;
  border-color: #fca5a5;
}
.batch-toolbar-btn {
  margin-left: 6px;
  padding: 2px 8px;
  font-size: 12px;
  border-radius: 8px;
}
/* 结算单号 */
.invoice-no {
  font-variant-numeric: tabular-nums;
  color: var(--ink);
  font-weight: 600;
  font-size: 13px;
  /* 单行显示：tabular-nums 下字符宽度不稳定，禁止换行避免折成两行 */
  white-space: nowrap;
}

/* 客户名称 */
.cust-name {
  font-weight: 600;
  color: var(--ink);
}

/* 当前审批人：缺权限/未指定负责人时高亮提示（与 VR 结算单列表一致） */
.pending-approver.has-warning {
  color: var(--red);
  font-weight: 600;
}
.pending-approver .warning-mark {
  display: inline-block;
  min-width: 14px;
  height: 14px;
  margin-left: 4px;
  border-radius: 50%;
  background: var(--red);
  color: white;
  font-size: 11px;
  line-height: 14px;
  text-align: center;
}

/* 金额 */
.amount {
  font-weight: 500;
  color: var(--ink);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.amount-final {
  font-size: 14px;
  font-weight: 600;
  color: var(--primary);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.text-danger {
  color: var(--red);
  white-space: nowrap;
}
.text-success {
  color: var(--green, #10b981);
  white-space: nowrap;
}
.cell-nowrap {
  white-space: nowrap;
}

/* 行点击进详情：指针样式（DataTable 行高亮由组件内置） */
:deep(.arco-table-tr.row-clickable) {
  cursor: pointer;
}
</style>
