<template>
  <a-modal
    v-model:visible="isVisible"
    title="提交结算单"
    width="520px"
    :confirm-loading="loading"
    @before-ok="handleSubmit"
    @cancel="handleCancel"
  >
    <div class="submit-modal-hint">
      请确认结算单信息。如需减免，请填写以下字段；无减免可直接提交。
      <div v-if="approvalHint" class="approval-hint">{{ approvalHint }}</div>
    </div>
    <a-form ref="formRef" :model="form" :rules="rules" layout="vertical">
      <a-form-item
        field="discount_amount"
        label="减免金额"
        help="正值为减免，负值为加价；不填则无减免"
      >
        <a-input-number
          v-model="form.discount_amount"
          placeholder="请输入减免金额（可为负值）"
          :precision="2"
          style="width: 100%"
        >
          <template #prefix>¥</template>
        </a-input-number>
      </a-form-item>
      <a-form-item field="reason" label="减免说明">
        <a-textarea
          v-model="form.reason"
          placeholder="填写了减免金额时必填"
          :max-length="500"
          show-word-limit
          :auto-size="{ minRows: 2, maxRows: 4 }"
        />
      </a-form-item>
      <a-form-item field="attachment" label="附件（选填）">
        <a-upload
          v-model:file-list="fileList"
          :limit="1"
          :auto-upload="false"
          accept=".pdf,.jpg,.png,.xlsx,.xls"
          @change="handleFileChange"
        >
          <template #upload-button>
            <a-button>
              <template #icon>+</template>
              选择文件
            </a-button>
          </template>
        </a-upload>
      </a-form-item>
    </a-form>
  </a-modal>
</template>

<script setup lang="ts">
import { ref, reactive, computed, watch, nextTick } from 'vue'
import { Message } from '@arco-design/web-vue'
import type { FormInstance } from '@arco-design/web-vue'
import { handleError } from '@/utils/errorHandler'
import { submitInvoice, uploadDiscountAttachment } from '@/api/billing'
import type { Invoice } from '@/api/billing'

const props = defineProps<{
  visible: boolean
  invoiceId?: number
  /** 提交目标结算单（用于展示提交后的审批路径） */
  invoice?: Invoice | null
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  success: []
}>()

const isVisible = computed({
  get: () => props.visible,
  set: (val) => emit('update:visible', val),
})

// 与后端 `_route_on_submit` 同口径：对账=否跳过运营/销售确认；对账=是按经理配置逐节点进入
const approvalHint = computed(() => {
  const inv = props.invoice
  if (!inv) return ''
  const hasDiscount = (inv.discount_amount ?? 0) !== 0
  const tail = hasDiscount ? '减免审批 → 客户确认' : '客户确认'
  if (inv.customer_require_reconciliation !== true) {
    return `该客户未开启对账，提交后将跳过运营/销售确认，直接进入${tail}`
  }
  if (inv.customer_manager_id) {
    return inv.customer_sales_manager_id
      ? `提交后将进入：运营经理确认 → 销售经理确认 → ${tail}`
      : `提交后将进入：运营经理确认 → ${tail}`
  }
  if (inv.customer_sales_manager_id) {
    return `提交后将进入：销售经理确认 → ${tail}`
  }
  return `提交后将直接进入${tail}`
})

const formRef = ref<FormInstance>()
const loading = ref(false)

const form = reactive({
  discount_amount: undefined as number | undefined,
  reason: '',
  attachment: undefined as File | undefined,
})

// a-upload 文件列表（受控）
const fileList = ref<{ file?: File; [key: string]: unknown }[]>([])

// 每次打开弹窗时重置表单
watch(
  () => props.visible,
  (val) => {
    if (val) {
      form.discount_amount = undefined
      form.reason = ''
      form.attachment = undefined
      fileList.value = []
      nextTick(() => {
        formRef.value?.clearValidate()
      })
    }
  }
)

const rules = {
  discount_amount: [
    {
      validator: (v: number | undefined, cb: (e?: string) => void) => {
        if (v === undefined || v === null) cb()
        else if (v === 0) cb('减免金额不能为 0')
        else cb()
      },
    },
  ],
  reason: [
    {
      validator: (v: string, cb: (e?: string) => void) => {
        if (form.discount_amount !== undefined && form.discount_amount !== 0 && !v) {
          cb('填写了减免金额时，减免说明为必填')
        } else cb()
      },
    },
  ],
}

const handleFileChange = (fileList: { file?: File; [key: string]: unknown }[]) => {
  // 空数组（移除附件）必须清空；length>0 守卫会导致移除无效、条目残留
  form.attachment = fileList?.[0]?.file
}

const handleCancel = () => {
  emit('update:visible', false)
}

const handleSubmit = async () => {
  if (!props.invoiceId) return false

  // 表单验证（validate 失败时会 throw）
  try {
    const errors = await formRef.value?.validate()
    if (errors) return false
  } catch {
    return false
  }

  loading.value = true
  try {
    // 如果选择了附件文件，先上传
    let attachmentPath: string | undefined
    if (form.attachment) {
      try {
        const uploadRes = await uploadDiscountAttachment(form.attachment)
        attachmentPath = (uploadRes.data as { file_path?: string })?.file_path
      } catch (error) {
        // 透传后端真实错误（无权限/大小超限/类型不符），不吞成统一文案
        handleError(error, '附件上传失败')
        return false
      }
    }

    await submitInvoice(props.invoiceId, {
      discount_amount: form.discount_amount,
      discount_reason: form.reason || undefined,
      discount_attachment: attachmentPath,
    })
    emit('success')
    Message.success('结算单已提交')
    return true
  } catch (error) {
    handleError(error)
    return false
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.submit-modal-hint {
  margin-bottom: 16px;
  padding: 8px 12px;
  background: #f0f5ff;
  border-radius: 8px;
  font-size: 13px;
  color: #475569;
  line-height: 1.6;
}

.approval-hint {
  margin-top: 4px;
  color: #b45309;
  font-weight: 500;
}
</style>
