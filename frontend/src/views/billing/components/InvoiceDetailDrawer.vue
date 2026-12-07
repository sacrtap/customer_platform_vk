<template>
  <a-drawer
    v-model:visible="isVisible"
    title="结算单详情"
    width="720px"
    unmount-on-close
    :footer="false"
  >
    <template v-if="invoice">
      <div class="drawer-content">
        <div class="detail-header">
          <div class="detail-title">
            <h2>{{ invoice.invoice_no }}</h2>
            <InvoiceStatusBadge :status="invoice.status" />
            <span v-if="invoice.is_auto_generated" class="tag blue">自动</span>
          </div>
        </div>

        <!-- 审批流程状态条 -->
        <div v-if="invoice.status !== 'cancelled'" class="flow-steps">
          <a-steps :current="flowStepIndex" size="small" :status="flowStepsStatus">
            <a-step title="创建" :description="invoice.created_by_name || undefined" />
            <a-step title="运营确认" :description="stepDescription('ops')" />
            <a-step title="销售确认" :description="stepDescription('sales')" />
            <a-step title="客户确认" :description="stepDescription('customer')" />
            <!-- 客户确认后由后端自动扣款（confirm_invoice → _execute_deduction），
                 故「客户确认」与「结算」合并为一步；paid 为旧流程兼容态，同落此步 -->
            <a-step title="已结算" :description="flowSettledDescription || undefined" />
          </a-steps>
        </div>
        <div v-else class="flow-steps flow-cancelled">
          <a-steps :current="0" size="small" status="error">
            <a-step title="已取消" :description="invoice.cancelled_name || undefined" />
          </a-steps>
        </div>

        <!-- 待审批人缺失/缺权限：节点可能卡住，明确提示（与 VR 结算单详情一致） -->
        <a-alert v-if="invoice.pending_approver?.warning" type="warning" class="approver-warning">
          <template #title>审批节点提醒</template>
          {{ invoice.pending_approver.warning }}
        </a-alert>

        <a-descriptions :column="2" bordered size="small" class="detail-info">
          <a-descriptions-item label="客户名称">
            <a-link @click="emit('go-customer', invoice.customer_id)">{{
              invoice.customer_name
            }}</a-link>
          </a-descriptions-item>
          <a-descriptions-item label="结算周期">
            {{ formatDate(invoice.period_start) }} ~
            {{ formatDate(invoice.period_end) }}
          </a-descriptions-item>
          <!-- 结算账户（代扣余额）：客户确认前可改，确认后锁定 -->
          <a-descriptions-item label="结算账户">
            <div class="settlement-account-cell">
              <a-tag v-if="invoice.settlement_account_name" color="arcoblue">
                {{ invoice.settlement_account_name }}
              </a-tag>
              <span v-else class="subtle">自身</span>
              <a-button
                v-if="canEditSettlementAccount"
                type="text"
                size="mini"
                @click="accountDialogVisible = true"
                >{{ invoice.settlement_account_id ? '修改' : '设置' }}</a-button
              >
              <span v-else-if="invoice.settlement_account_id" class="locked-tip">已锁定</span>
            </div>
          </a-descriptions-item>
          <a-descriptions-item label="总金额">{{
            formatCurrency(invoice.total_amount)
          }}</a-descriptions-item>
          <a-descriptions-item label="减免金额">
            <span
              v-if="invoice.discount_amount && invoice.discount_amount !== 0"
              :class="invoice.discount_amount > 0 ? 'text-danger' : 'text-success'"
            >
              {{ invoice.discount_amount > 0 ? '-' : '+'
              }}{{ formatCurrency(Math.abs(invoice.discount_amount)) }}
            </span>
            <span v-else class="subtle">无减免</span>
          </a-descriptions-item>
          <a-descriptions-item
            v-if="
              invoice.discount_reason || (invoice.discount_amount && invoice.discount_amount !== 0)
            "
            label="减免说明"
            :span="2"
            >{{ invoice.discount_reason || '—' }}</a-descriptions-item
          >
          <a-descriptions-item v-if="invoice.discount_attachment" label="减免附件" :span="2">
            <a :href="invoice.discount_attachment" target="_blank" download class="attachment-link"
              >查看附件</a
            >
          </a-descriptions-item>
          <!-- 减免审批结果（有减免时展示，与 VR 结算单详情一致） -->
          <template v-if="invoice.discount_amount && invoice.discount_amount !== 0">
            <a-descriptions-item label="减免审批人">
              {{ invoice.discount_approver_name || '—' }}
            </a-descriptions-item>
            <a-descriptions-item label="减免审批时间">
              {{ formatDateTime(invoice.discount_approved_at) }}
            </a-descriptions-item>
            <a-descriptions-item
              v-if="invoice.discount_approval_comment"
              label="审批意见"
              :span="2"
              >{{ invoice.discount_approval_comment }}</a-descriptions-item
            >
          </template>
          <a-descriptions-item label="最终结算金额">
            <span class="amount-final">{{ formatCurrency(invoice.final_amount) }}</span>
          </a-descriptions-item>
          <!-- 包年段只作应收凭据、不扣余额：展示实扣金额，避免把 final_amount 误认为扣款额 -->
          <a-descriptions-item v-if="(invoice.package_excluded_amount ?? 0) > 0" label="本次实扣">
            <span class="amount-final">{{ formatCurrency(invoice.deductible_amount ?? 0) }}</span>
            <span class="amount-hint"
              >包年段 {{ formatCurrency(invoice.package_excluded_amount) }} 不扣余额</span
            >
          </a-descriptions-item>
          <a-descriptions-item v-if="invoice.detail_file_status" label="明细文件">
            <div class="detail-file-section">
              <span v-if="invoice.detail_file_status === 'completed'" class="file-status completed"
                >✅ 已生成</span
              >
              <span
                v-else-if="invoice.detail_file_status === 'generating'"
                class="file-status generating"
                >⏳ 生成中...</span
              >
              <span v-else-if="invoice.detail_file_status === 'failed'" class="file-status failed"
                >❌ 生成失败</span
              >
              <span v-else class="file-status pending">— 待生成</span>
              <button
                v-if="can('billing:view') && invoice.detail_file_status === 'completed'"
                class="btn btn-sm"
                :disabled="downloading"
                @click="handleDownload"
              >
                下载明细
              </button>
              <button
                v-if="can('billing:detail_regenerate') && invoice.detail_file_status === 'failed'"
                class="btn btn-sm"
                :disabled="regenerating"
                @click="handleRegenerate"
              >
                重新生成
              </button>
            </div>
          </a-descriptions-item>
        </a-descriptions>

        <div class="detail-section">
          <div class="section-header"><h3>计费明细</h3></div>
          <div class="table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <th style="width: 80px">计费类型</th>
                  <th style="width: 80px">设备类型</th>
                  <th style="width: 70px">楼层</th>
                  <th style="width: 90px">用量</th>
                  <th>计费规则</th>
                  <th style="width: 120px">小计</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(item, idx) in invoice.items || []" :key="item.id || idx">
                  <td>
                    <span :class="['pricing-tag', `pricing-${item.pricing_type}`]">
                      {{ pricingTypeText(item.pricing_type) }}
                    </span>
                  </td>
                  <td>{{ item.device_type || '—' }}</td>
                  <td>
                    <span
                      v-if="item.layer_type"
                      class="tag"
                      :class="item.layer_type === 'multi' ? 'violet' : 'blue'"
                    >
                      {{ item.layer_type === 'multi' ? '多层' : '单层' }}
                    </span>
                    <span v-else class="subtle">—</span>
                  </td>
                  <td>
                    <div class="rule-detail">
                      <div v-for="(line, lIdx) in formatQuantity(item)" :key="lIdx">{{ line }}</div>
                    </div>
                  </td>
                  <td>
                    <div class="rule-detail">
                      <div v-for="(line, rIdx) in formatRuleDetail(item)" :key="rIdx">
                        {{ line }}
                      </div>
                    </div>
                  </td>
                  <td>
                    <span class="amount">{{
                      formatCurrency(item.subtotal || item.quantity * item.unit_price)
                    }}</span>
                  </td>
                </tr>
                <tr v-if="!invoice.items || invoice.items.length === 0">
                  <td :colspan="6" class="empty-state">该客户未配置计费规则或本周期无用量数据</td>
                </tr>
              </tbody>
              <tfoot v-if="(invoice.items || []).length > 0">
                <tr class="usage-total-row">
                  <td colspan="3">用量总计</td>
                  <td class="amount">{{ formatItemNumber(totalUsage) }}</td>
                  <td colspan="2"></td>
                </tr>
              </tfoot>
            </table>
          </div>
        </div>

        <!-- 减免修改历史（与 VR 结算单详情共用 DiscountHistoryTable，标题与外框由组件自带） -->
        <DiscountHistoryTable
          v-if="invoice.discount_history && invoice.discount_history.length > 0"
          :histories="invoice.discount_history"
        />

        <div class="detail-section">
          <div class="section-header"><h3>操作记录</h3></div>
          <InvoiceTimeline :invoice="invoice" />
        </div>

        <div class="action-section">
          <button
            v-if="can('billing:invoice_submit') && invoice.status === 'draft'"
            class="btn primary"
            @click="emit('submit', invoice.id)"
          >
            提交
          </button>
          <!-- 修改减免：draft / pending_ops / pending_sales / pending_discount_approval 可改
               （与后端 InvoiceService.apply_discount 对齐；pending_customer 起减免已进入/
               完成审批，不可再改，避免绕过减免审批；审批节点重新提交视为重新申请） -->
          <button
            v-if="
              can('billing:discount_apply') &&
              ['draft', 'pending_ops', 'pending_sales', 'pending_discount_approval'].includes(
                invoice.status
              )
            "
            class="btn"
            @click="emit('edit-discount', invoice.id)"
          >
            {{ invoice.discount_amount ? '修改减免' : '设置减免' }}
          </button>
          <!-- 移除减免：与修改减免同一窗口；审批节点移除等于撤回减免申请（后端退回确认节点） -->
          <button
            v-if="
              can('billing:discount_apply') &&
              invoice.discount_amount &&
              ['draft', 'pending_ops', 'pending_sales', 'pending_discount_approval'].includes(
                invoice.status
              )
            "
            class="btn btn-danger"
            @click="emit('remove-discount', invoice.id)"
          >
            移除减免
          </button>
          <!-- 运营经理确认：非指定经理时禁用并提示 -->
          <template v-if="can('billing:ops_approve') && invoice.status === 'pending_ops'">
            <button
              v-if="canConfirmOps"
              class="btn primary"
              @click="emit('confirm-ops', invoice.id)"
            >
              运营经理确认
            </button>
            <a-tooltip v-else :content="opsDisabledTip" position="top">
              <span class="btn primary disabled">运营经理确认</span>
            </a-tooltip>
            <!-- 回退至上一步：pending_ops → draft（与确认同权限 + 同身份校验） -->
            <button v-if="canConfirmOps" class="btn" @click="emit('rollback', invoice.id)">
              回退
            </button>
          </template>
          <!-- 销售经理确认：非指定经理时禁用并提示 -->
          <template v-if="can('billing:sales_approve') && invoice.status === 'pending_sales'">
            <button
              v-if="canConfirmSales"
              class="btn primary"
              @click="emit('confirm-sales', invoice.id)"
            >
              销售经理确认
            </button>
            <a-tooltip v-else :content="salesDisabledTip" position="top">
              <span class="btn primary disabled">销售经理确认</span>
            </a-tooltip>
            <!-- 回退至上一步：pending_sales → pending_ops（与确认同权限 + 同身份校验） -->
            <button v-if="canConfirmSales" class="btn" @click="emit('rollback', invoice.id)">
              回退
            </button>
          </template>
          <!-- 减免审批：仅 pending_discount_approval 状态可操作 -->
          <template
            v-if="can('billing:discount_approve') && invoice.status === 'pending_discount_approval'"
          >
            <button class="btn primary" @click="emit('approve-discount', invoice.id)">
              审批通过
            </button>
            <button class="btn btn-danger" @click="emit('reject-discount', invoice.id)">
              审批驳回
            </button>
          </template>
          <template v-if="can('billing:confirm') && invoice.status === 'pending_customer'">
            <button class="btn primary" @click="emit('confirm', invoice.id)">客户确认</button>
            <!-- 回退至销售确认：与客户确认同权限（后端 pending_customer → pending_sales） -->
            <button class="btn" @click="emit('rollback', invoice.id)">回退</button>
          </template>
          <button
            v-if="can('billing:confirm') && invoice.status === 'customer_confirmed'"
            class="btn primary"
            :disabled="retrying"
            @click="emit('retry-deduction', invoice.id)"
          >
            {{ retrying ? '扣款中...' : '重试扣款' }}
          </button>
          <button
            v-if="
              can('billing:invoice_submit') &&
              ['draft', 'pending_ops', 'pending_sales', 'pending_customer'].includes(invoice.status)
            "
            class="btn btn-danger"
            @click="emit('cancel', invoice.id)"
          >
            取消结算单
          </button>
          <button class="btn" @click="isVisible = false">关闭</button>
        </div>
      </div>
    </template>

    <!-- 结算账户编辑弹窗（代扣余额）：审批流中可改，留空=用客户自身余额 -->
    <a-modal
      v-model:visible="accountDialogVisible"
      title="设置结算账户"
      :width="480"
      @ok="handleSettlementAccountSubmit"
      @cancel="accountDialogVisible = false"
    >
      <a-form :model="accountForm" layout="vertical">
        <a-form-item label="结算账户" extra="留空表示使用客户自身余额结算；客户确认后不可修改">
          <CustomerAutoComplete
            v-model="accountForm.settlement_account_id"
            placeholder="请输入客户名称搜索"
            :width="'100%'"
          />
        </a-form-item>
        <div class="form-tip">
          当前客户：{{ invoice?.customer_name || '-' }}（不能选择客户自身）
        </div>
      </a-form>
    </a-modal>
  </a-drawer>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useUserStore } from '@/stores/user'
import { formatCurrency, formatDate, formatDateTime } from '@/utils/formatters'
import {
  pricingTypeText,
  formatQuantity,
  formatRuleDetail,
  formatItemNumber,
} from '@/utils/invoiceFormatters'
import { downloadInvoiceDetail, regenerateInvoiceDetail } from '@/api/billing'
import type { Invoice } from '@/api/billing'
import InvoiceStatusBadge from '@/components/invoice/InvoiceStatusBadge.vue'
import InvoiceTimeline from '@/components/invoice/InvoiceTimeline.vue'
import DiscountHistoryTable from '@/components/common/DiscountHistoryTable.vue'
import CustomerAutoComplete from '@/components/CustomerAutoComplete.vue'

const props = defineProps<{
  visible: boolean
  invoice: Invoice | null
  retrying?: boolean
}>()

interface InvoiceDrawerEmits {
  (e: 'update:visible', value: boolean): void
  (e: 'submit', id: number): void
  (e: 'edit-discount', id: number): void
  (e: 'remove-discount', id: number): void
  (e: 'confirm-ops', id: number): void
  (e: 'confirm-sales', id: number): void
  (e: 'rollback', id: number): void
  (e: 'approve-discount', id: number): void
  (e: 'reject-discount', id: number): void
  (e: 'confirm', id: number): void
  (e: 'retry-deduction', id: number): void
  (e: 'cancel', id: number): void
  (e: 'go-customer', id: number): void
  (e: 'regenerate-detail', id: number): void
  (e: 'update-settlement-account', invoiceId: number, accountId: number | null): void
}

const emit = defineEmits<InvoiceDrawerEmits>()

const userStore = useUserStore()
const can = (p: string) => userStore.hasPermission(p)

// 计费明细用量总计（表格底部汇总行）：按单数（order_count）汇总，
// order_count 缺失时回退 quantity（防御历史/异常数据）
const totalUsage = computed(() =>
  (props.invoice?.items || []).reduce((s, i) => s + (Number(i.order_count ?? i.quantity) || 0), 0)
)

// ===== 结算账户（代扣余额）编辑 =====
const accountDialogVisible = ref(false)
const accountForm = reactive<{ settlement_account_id: number | null | undefined }>({
  settlement_account_id: undefined,
})

// 审批流中（draft/pending_ops/pending_sales/pending_discount_approval/pending_customer）
// 且具备编辑权限才可修改
const canEditSettlementAccount = computed(() => {
  if (!props.invoice) return false
  if (!can('billing:edit')) return false
  return [
    'draft',
    'pending_ops',
    'pending_sales',
    'pending_discount_approval',
    'pending_customer',
  ].includes(props.invoice.status)
})

// 打开弹窗时回填当前值
watch(accountDialogVisible, (val) => {
  if (val) {
    accountForm.settlement_account_id = props.invoice?.settlement_account_id ?? undefined
  }
})

const handleSettlementAccountSubmit = () => {
  if (!props.invoice) return
  const accountId = accountForm.settlement_account_id ?? null
  // 前端自引用校验（与后端双保险）
  if (accountId !== null && accountId === props.invoice.customer_id) {
    Message.warning('结算账户不能选择客户自身')
    return
  }
  emit('update-settlement-account', props.invoice.id, accountId)
  accountDialogVisible.value = false
}

const isVisible = computed({
  get: () => props.visible,
  set: (val) => emit('update:visible', val),
})

// ===== 经理身份校验：仅该客户指定的运营/销售经理可点击对应确认按钮 =====
// 超级管理员若非该客户指定经理，同样不可操作（与后端校验保持一致）
const currentUserId = computed(() => userStore.userInfo?.id)

// 是否可点击「运营经理确认」
const canConfirmOps = computed(() => {
  if (!props.invoice) return false
  return currentUserId.value === props.invoice.customer_manager_id
})

// 是否可点击「销售经理确认」
const canConfirmSales = computed(() => {
  if (!props.invoice) return false
  return currentUserId.value === props.invoice.customer_sales_manager_id
})

// 禁用时的 hover 提示文案
const opsDisabledTip = computed(() => {
  if (!props.invoice) return ''
  if (!props.invoice.customer_manager_id) {
    return '该客户尚未指定运营经理，无法确认'
  }
  return '您不是该客户指定的运营经理，无法确认'
})

const salesDisabledTip = computed(() => {
  if (!props.invoice) return ''
  if (!props.invoice.customer_sales_manager_id) {
    return '该客户尚未指定销售经理，无法确认'
  }
  return '您不是该客户指定的销售经理，无法确认'
})

// ===== 审批流程状态条 =====
// 流程共 5 步：创建 → 运营确认 → 客户确认前的各级确认 → 客户确认 → 已结算
// 客户确认后由后端自动扣款（InvoiceService.confirm_invoice → _execute_deduction），
// 成功即 completed，故「客户确认」与「结算」合并为末步「已结算」；
// paid 为旧流程（线下付款）兼容态，同落末步。
// 注意：Arco Steps 的 current 是 1-based 步号（内部 stepNumber = index + 1，
// getStatus 比较 step < current），故此处映射必须用 1-based：draft=1 表示
// 流程走到第 1 步「创建」。早年用 0-based 导致 draft 单整条流程无高亮、
// completed 单高亮错步，属显示层 bug。
const STATUS_TO_STEP: Record<string, number> = {
  draft: 1,
  pending_ops: 2,
  pending_sales: 3,
  pending_discount_approval: 4,
  pending_customer: 4,
  customer_confirmed: 5,
  paid: 5,
  completed: 5,
}
const flowStepIndex = computed(() => {
  if (!props.invoice) return 1
  return STATUS_TO_STEP[props.invoice.status] ?? 1
})

// 步骤条描述：pending 节点显示「待谁确认」（实时取客户当前负责人），
// 已确认显示确认人。客户确认步在减免审批阶段同样落此步（无独立步骤，与 VR 同口径）。
const stepDescription = (node: 'ops' | 'sales' | 'customer'): string | undefined => {
  const inv = props.invoice
  if (!inv) return undefined
  const approver = inv.pending_approver
  if (node === 'ops') {
    if (inv.status === 'pending_ops') return `待${approver?.user_name || '运营经理'}确认`
    return inv.ops_confirmed_name || undefined
  }
  if (node === 'sales') {
    if (inv.status === 'pending_sales') return `待${approver?.user_name || '销售经理'}确认`
    return inv.sales_confirmed_name || undefined
  }
  if (inv.status === 'pending_discount_approval') return '待减免审批'
  if (inv.status === 'pending_customer') return `待${approver?.user_name || '销售经理'}确认`
  return inv.customer_confirmed_name || undefined
}

// customer_confirmed = 客户已确认但自动扣款失败/进行中：末步标红提示需重试扣款，
// 避免误显示为「已结算完成」（当前仅 customer_confirmed 会走到这里，
// completed/paid 均为终态）。
const flowStepsStatus = computed(() =>
  props.invoice?.status === 'customer_confirmed' ? 'error' : 'process'
)
const flowSettledDescription = computed(() =>
  props.invoice?.status === 'customer_confirmed' ? '扣款失败，待重试' : undefined
)

// ===== 明细文件下载/重试 =====
const downloading = ref(false)
const regenerating = ref(false)

const handleDownload = async () => {
  if (!props.invoice) return
  downloading.value = true
  try {
    const res = await downloadInvoiceDetail(props.invoice.id)
    const url = window.URL.createObjectURL(new Blob([res.data]))
    const link = document.createElement('a')
    link.href = url
    link.download = `${props.invoice.customer_name}-${props.invoice.invoice_no}.xlsx`
    link.click()
    window.URL.revokeObjectURL(url)
  } catch {
    Message.error('下载失败')
  } finally {
    downloading.value = false
  }
}

const handleRegenerate = async () => {
  if (!props.invoice) return
  regenerating.value = true
  try {
    await regenerateInvoiceDetail(props.invoice.id)
    Message.success('明细文件重新生成中')
    // 通知父组件启动轮询
    emit('regenerate-detail', props.invoice.id)
  } catch {
    Message.error('操作失败')
  } finally {
    regenerating.value = false
  }
}
</script>

<style scoped>
/* 抽屉级公共样式与 VR 结算单详情共用单一来源，避免两份定义漂移 */
@import '@/styles/detail-drawer.css';

.amount-hint {
  margin-left: 8px;
  font-size: 12px;
  color: var(--muted, #86909c);
}

.flow-steps :deep(.arco-steps) {
  padding: 4px 0;
}
.flow-steps :deep(.arco-steps-item-title) {
  font-size: 13px;
}
.flow-steps :deep(.arco-steps-item-description) {
  font-size: 12px;
  max-width: 100px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
/* 表格容器 */
.table-wrap {
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 15px;
}
.table {
  width: 100%;
  border-collapse: collapse;
  background: white;
  table-layout: auto;
}
.table th,
.table td {
  padding: 10px 10px;
  border-bottom: 1px solid #edf2f7;
  text-align: left;
  white-space: nowrap;
}
.table th {
  background: #f8fafc;
  color: #334155;
  font-size: 12px;
  font-weight: 600;
}
.table tbody tr {
  transition: background 0.15s;
}
.table tbody tr:hover td {
  background: #f8fbff;
}
/* 用量总计汇总行 */
.usage-total-row td {
  font-weight: 600;
  background: #f8fafc;
  border-bottom: none;
}

/* 金额 */
.amount {
  font-weight: 500;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}
.incremental-cell {
  display: block;
  font-size: 11px;
  color: #64748b;
}

/* 计费类型标签 */
.pricing-tag {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 4px;
  font-size: 12px;
  font-weight: 600;
}
.pricing-fixed {
  background: #e0f2fe;
  color: #0284c7;
}
.pricing-tiered {
  background: #dcfce7;
  color: #16a34a;
}
.pricing-package {
  background: #fef3c7;
  color: #d97706;
}

/* 计费规则详情（多行文本） */
.rule-detail {
  font-size: 12px;
  line-height: 1.6;
  color: #475569;
}
/* 空状态 */
.empty-state {
  text-align: center;
  padding: 32px 20px;
  color: var(--muted);
  font-size: 14px;
}

.settlement-account-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}
.settlement-account-cell .locked-tip {
  font-size: 12px;
  color: var(--muted);
}
.form-tip {
  font-size: 12px;
  color: var(--muted);
  margin-top: 4px;
}
</style>
