<template>
  <a-drawer
    v-model:visible="isVisible"
    title="VR结算单详情"
    width="720px"
    unmount-on-close
    :footer="false"
  >
    <template v-if="settlement">
      <div class="drawer-content">
        <div class="detail-header">
          <div class="detail-title">
            <h2>{{ settlement.settlement_no }}</h2>
            <span class="tag" :class="getVrSettlementStatusColor(settlement.status)">
              {{ getVrSettlementStatusLabel(settlement.status) }}
            </span>
          </div>
        </div>

        <!-- 审批流程状态条（5 步） -->
        <div v-if="settlement.status !== 'cancelled'" class="flow-steps">
          <a-steps :current="flowStepIndex" size="small" :status="flowStepsStatus">
            <a-step title="创建" :description="settlement.created_by_name || undefined" />
            <a-step title="客服主管审批" :description="stepDescription('cs')" />
            <a-step title="销售审批" :description="stepDescription('sales')" />
            <a-step title="客户确认" :description="stepDescription('customer')" />
            <!-- 客户确认后由后端自动扣款（confirm_customer → _execute_deduction），
                 成功即 completed，故「客户确认」与「结算」合并为末步「已完成」；
                 减免审批节点无独立步骤，与 Invoice 同口径（同落「客户确认」前一步） -->
            <a-step title="已完成" :description="flowSettledDescription || undefined" />
          </a-steps>
        </div>
        <div v-else class="flow-steps flow-cancelled">
          <a-steps :current="0" size="small" status="error">
            <a-step title="已取消" :description="settlement.cancelled_name || undefined" />
          </a-steps>
        </div>

        <!-- 待审批人缺失/缺权限：节点可能卡住，明确提示 -->
        <a-alert
          v-if="settlement.pending_approver?.warning"
          type="warning"
          class="approver-warning"
        >
          <template #title>审批节点提醒</template>
          {{ settlement.pending_approver.warning }}
        </a-alert>

        <a-descriptions :column="2" bordered size="small" class="detail-info">
          <a-descriptions-item label="客户名称">
            {{ settlement.customer_name || `#${settlement.customer_id}` }}
          </a-descriptions-item>
          <a-descriptions-item label="结算周期">
            {{ formatDate(settlement.period_start) }} ~ {{ formatDate(settlement.period_end) }}
          </a-descriptions-item>
          <a-descriptions-item label="总金额">{{
            formatCurrency(settlement.total_amount)
          }}</a-descriptions-item>
          <a-descriptions-item label="减免金额">
            <span
              v-if="settlement.discount_amount && settlement.discount_amount !== 0"
              :class="settlement.discount_amount > 0 ? 'text-danger' : 'text-success'"
            >
              {{ settlement.discount_amount > 0 ? '-' : '+'
              }}{{ formatCurrency(Math.abs(settlement.discount_amount)) }}
            </span>
            <span v-else class="subtle">无减免</span>
          </a-descriptions-item>
          <a-descriptions-item
            v-if="
              settlement.discount_reason ||
              (settlement.discount_amount && settlement.discount_amount !== 0)
            "
            label="减免说明"
            :span="2"
            >{{ settlement.discount_reason || '—' }}</a-descriptions-item
          >
          <a-descriptions-item v-if="settlement.discount_attachment" label="减免附件" :span="2">
            <a
              :href="settlement.discount_attachment"
              target="_blank"
              download
              class="attachment-link"
              >查看附件</a
            >
          </a-descriptions-item>
          <!-- 减免审批结果（独立减免审批节点写入） -->
          <template v-if="settlement.discount_amount && settlement.discount_amount !== 0">
            <a-descriptions-item label="减免审批人">
              {{ settlement.discount_approver_name || '—' }}
            </a-descriptions-item>
            <a-descriptions-item label="减免审批时间">
              {{ formatDateTime(settlement.discount_approved_at) }}
            </a-descriptions-item>
            <a-descriptions-item
              v-if="settlement.discount_approval_comment"
              label="审批意见"
              :span="2"
              >{{ settlement.discount_approval_comment }}</a-descriptions-item
            >
          </template>
          <a-descriptions-item label="最终结算金额">
            <span class="amount-final">{{ formatCurrency(settlement.final_amount) }}</span>
          </a-descriptions-item>
          <a-descriptions-item label="创建时间">
            {{ formatDateTime(settlement.created_at) }}
          </a-descriptions-item>
          <a-descriptions-item label="明细文件">
            <!-- 与结算单管理详情同一交互：状态文本 + 「下载明细」按钮，样式共用 detail-drawer.css -->
            <div class="detail-file-section">
              <span v-if="settlement.detail_file_path" class="file-status completed"
                >✅ 已生成</span
              >
              <span v-else class="file-status pending">— 无明细文件</span>
              <button
                v-if="can('vr_settlement:view') && settlement.detail_file_path"
                class="btn btn-sm"
                @click="handleDownloadDetail"
              >
                下载明细
              </button>
            </div>
          </a-descriptions-item>
          <a-descriptions-item v-if="settlement.remark" label="备注说明" :span="2">
            <span class="remark-text">{{ settlement.remark }}</span>
          </a-descriptions-item>
        </a-descriptions>

        <!-- 减免修改历史（与结算单管理详情共用 DiscountHistoryTable，标题与外框由组件自带） -->
        <DiscountHistoryTable
          v-if="settlement.discount_history && settlement.discount_history.length > 0"
          :histories="settlement.discount_history"
        />

        <!-- 操作记录：状态流转时间线（创建→客服主管→销售→减免审批→客户确认→完成/取消） -->
        <div class="detail-section">
          <div class="section-header"><h3>操作记录</h3></div>
          <VrSettlementTimeline :settlement="settlement" />
        </div>

        <div class="action-section">
          <button
            v-if="can('vr_settlement:create') && settlement.status === 'draft'"
            class="btn primary"
            @click="emit('submit', settlement.id)"
          >
            提交
          </button>
          <!-- 设置/修改减免：进入减免审批节点前可改（draft / pending_cs_supervisor / pending_sales）；
               减免审批节点起锁定（防止绕过已提交的减免审批） -->
          <button
            v-if="
              can('vr_settlement:discount_apply') &&
              ['draft', 'pending_cs_supervisor', 'pending_sales'].includes(settlement.status)
            "
            class="btn"
            @click="emit('edit-discount', settlement.id)"
          >
            {{ settlement.discount_amount ? '修改减免' : '设置减免' }}
          </button>
          <!-- 移除减免：与修改减免同一窗口（进入减免审批节点后锁定，需先驳回） -->
          <button
            v-if="
              can('vr_settlement:discount_apply') &&
              settlement.discount_amount &&
              ['draft', 'pending_cs_supervisor', 'pending_sales'].includes(settlement.status)
            "
            class="btn btn-danger"
            @click="emit('remove-discount', settlement.id)"
          >
            移除减免
          </button>
          <!-- 客服主管审批 -->
          <button
            v-if="can('vr_settlement:cs_approve') && settlement.status === 'pending_cs_supervisor'"
            class="btn primary"
            @click="emit('confirm-cs', settlement.id)"
          >
            客服主管审批
          </button>
          <!-- 回退至上一步：pending_cs_supervisor → draft（与审批同权限，无身份校验） -->
          <button
            v-if="can('vr_settlement:cs_approve') && settlement.status === 'pending_cs_supervisor'"
            class="btn"
            @click="emit('rollback', settlement.id)"
          >
            回退
          </button>
          <!-- 销售审批：非指定销售时禁用并提示 -->
          <template
            v-if="can('vr_settlement:sales_approve') && settlement.status === 'pending_sales'"
          >
            <button
              v-if="canConfirmSales"
              class="btn primary"
              @click="emit('confirm-sales', settlement.id)"
            >
              销售审批
            </button>
            <a-tooltip v-else :content="salesDisabledTip" position="top">
              <span class="btn primary disabled">销售审批</span>
            </a-tooltip>
            <!-- 回退至上一步：pending_sales → pending_cs_supervisor（与审批同权限 + 同身份校验） -->
            <button v-if="canConfirmSales" class="btn" @click="emit('rollback', settlement.id)">
              回退
            </button>
          </template>
          <!-- 减免审批（独立节点，需 billing:discount_approve） -->
          <template
            v-if="
              can('billing:discount_approve') && settlement.status === 'pending_discount_approval'
            "
          >
            <button class="btn primary" @click="emit('approve', settlement.id)">审批通过</button>
            <button class="btn btn-danger" @click="emit('reject', settlement.id)">审批驳回</button>
          </template>
          <!-- 客户确认：非指定销售时禁用并提示（与销售审批同源身份校验） -->
          <template v-if="can('vr_settlement:confirm') && settlement.status === 'pending_customer'">
            <button
              v-if="canConfirmSales"
              class="btn primary"
              @click="emit('confirm', settlement.id)"
            >
              客户确认
            </button>
            <a-tooltip v-else :content="salesDisabledTip" position="top">
              <span class="btn primary disabled">客户确认</span>
            </a-tooltip>
            <!-- 回退至销售审批：与客户确认同权限 + 同身份校验（后端 pending_customer → pending_sales） -->
            <button v-if="canConfirmSales" class="btn" @click="emit('rollback', settlement.id)">
              回退
            </button>
          </template>
          <!-- 重试扣款：非指定销售时禁用（与客户确认同源身份校验） -->
          <button
            v-if="can('vr_settlement:confirm') && settlement.status === 'customer_confirmed'"
            class="btn primary"
            :disabled="retrying || !canConfirmSales"
            :title="canConfirmSales ? '' : salesDisabledTip"
            @click="canConfirmSales && emit('retry-deduction', settlement.id)"
          >
            {{ retrying ? '扣款中...' : '重试扣款' }}
          </button>
          <button
            v-if="
              can('vr_settlement:edit') &&
              [
                'draft',
                'pending_cs_supervisor',
                'pending_sales',
                'pending_discount_approval',
                'pending_customer',
              ].includes(settlement.status)
            "
            class="btn btn-danger"
            @click="emit('cancel', settlement.id)"
          >
            取消结算单
          </button>
          <button
            v-if="can('vr_settlement:delete') && settlement.status === 'draft'"
            class="btn btn-danger"
            @click="emit('delete', settlement.id)"
          >
            删除
          </button>
          <button class="btn" @click="isVisible = false">关闭</button>
        </div>
      </div>
    </template>
  </a-drawer>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useUserStore } from '@/stores/user'
import { formatCurrency, formatDate, formatDateTime } from '@/utils/formatters'
import {
  getVrSettlementStatusColor,
  getVrSettlementStatusLabel,
} from '@/constants/vrSettlementStatus'
import type { VrSettlement } from '@/api/vrSettlement'
import VrSettlementTimeline from '@/components/vr/VrSettlementTimeline.vue'
import DiscountHistoryTable from '@/components/common/DiscountHistoryTable.vue'

const props = defineProps<{
  visible: boolean
  settlement?: VrSettlement | null
  retrying?: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  submit: [id: number]
  'confirm-cs': [id: number]
  'confirm-sales': [id: number]
  rollback: [id: number]
  approve: [id: number]
  reject: [id: number]
  confirm: [id: number]
  'retry-deduction': [id: number]
  cancel: [id: number]
  delete: [id: number]
  'edit-discount': [id: number]
  'remove-discount': [id: number]
}>()

const isVisible = computed({
  get: () => props.visible,
  set: (val) => emit('update:visible', val),
})

const userStore = useUserStore()
const can = (p: string) => userStore.hasPermission(p)
const currentUserId = computed(() => userStore.userInfo?.id)

// ===== 明细文件下载（与结算单管理详情同一交互：按钮触发，而非裸链接） =====
// VR 明细文件是创建时上传的静态文件（detail_file_path），无生成状态机，
// 因此只有「已生成 / 无明细文件」两态，不涉及重新生成。
const handleDownloadDetail = () => {
  const s = props.settlement
  if (!s?.detail_file_path) return
  const link = document.createElement('a')
  link.href = s.detail_file_path
  link.download = s.detail_file_name || ''
  link.target = '_blank'
  document.body.appendChild(link)
  link.click()
  link.remove()
}

// ===== 销售身份校验：仅该客户指定的销售可点击「销售审批」「客户确认」=====
const canConfirmSales = computed(() => {
  if (!props.settlement) return false
  return currentUserId.value === props.settlement.customer_sales_manager_id
})

const salesDisabledTip = computed(() => {
  if (!props.settlement) return ''
  if (!props.settlement.customer_sales_manager_id) {
    return '该客户尚未指定销售，无法确认'
  }
  return '您不是该客户指定的销售，无法确认'
})

// ===== 审批流程状态条（5 步）=====
// 注意：Arco Steps 的 current 是 1-based 步号（与 InvoiceDetailDrawer 同一约定）。
// 减免审批节点无独立步骤，pending_discount_approval 与 pending_customer 同落第 4 步；
// customer_confirmed = 客户已确认但自动扣款失败/进行中：末步标红提示需重试扣款。
const STATUS_TO_STEP: Record<string, number> = {
  draft: 1,
  pending_cs_supervisor: 2,
  pending_sales: 3,
  pending_discount_approval: 4,
  pending_customer: 4,
  customer_confirmed: 5,
  completed: 5,
  cancelled: 1,
}
const flowStepIndex = computed(() => {
  if (!props.settlement) return 1
  return STATUS_TO_STEP[props.settlement.status] ?? 1
})

// 步骤条描述：pending 节点显示“待谁审批”（实时取客户当前销售），已确认显示确认人
const stepDescription = (node: 'cs' | 'sales' | 'customer'): string | undefined => {
  const s = props.settlement
  if (!s) return undefined
  const approver = s.pending_approver
  if (node === 'cs') {
    if (s.status === 'pending_cs_supervisor') return '待审批（客服主管）'
    return s.cs_supervisor_confirmed_name || undefined
  }
  if (node === 'sales') {
    if (s.status === 'pending_sales') {
      return `待${approver?.user_name || '销售经理'}审批`
    }
    return s.sales_confirmed_name || undefined
  }
  if (s.status === 'pending_customer') {
    return `待${approver?.user_name || '销售'}确认`
  }
  return s.customer_confirmed_name || undefined
}

const flowStepsStatus = computed(() =>
  props.settlement?.status === 'customer_confirmed' ? 'error' : 'process'
)
const flowSettledDescription = computed(() =>
  props.settlement?.status === 'customer_confirmed' ? '扣款失败，待重试' : undefined
)
</script>

<style scoped>
/* 抽屉级公共样式与结算单详情共用单一来源，避免两份定义漂移 */
@import '@/styles/detail-drawer.css';

/* Arco steps 默认字号偏大，720px 抽屉内多步的 description（人名）会截断/换行 */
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

/* 备注说明（VR 结算单特有字段，多行文本） */
.remark-text {
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
