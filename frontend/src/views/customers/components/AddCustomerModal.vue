<template>
  <a-modal
    v-model:visible="localVisible"
    title="新增客户"
    width="640px"
    :confirm-loading="loading"
    :mask-closable="false"
    @ok="handleConfirm"
    @cancel="handleCancel"
    @close="resetForm"
  >
    <a-form ref="formRef" :model="form" :rules="rules" layout="vertical">
      <a-row :gutter="16">
        <!-- 客户ID（必填） -->
        <a-col :span="12">
          <a-form-item field="company_id" label="客户ID">
            <a-input-number
              v-model="form.company_id"
              placeholder="请输入客户ID"
              :min="1"
              style="width: 100%"
              hide-button
            />
          </a-form-item>
        </a-col>
        <!-- 客户名称（必填） -->
        <a-col :span="12">
          <a-form-item field="name" label="客户名称">
            <a-input v-model="form.name" placeholder="请输入客户名称" allow-clear />
          </a-form-item>
        </a-col>
        <!-- 邮箱 -->
        <a-col :span="12">
          <a-form-item field="email" label="邮箱">
            <a-input v-model="form.email" placeholder="请输入邮箱" allow-clear />
          </a-form-item>
        </a-col>
        <!-- 账号类型 -->
        <a-col :span="12">
          <a-form-item field="account_type" label="账号类型">
            <a-select v-model="form.account_type" placeholder="请选择" allow-clear>
              <a-option v-for="opt in ACCOUNT_TYPE_OPTIONS" :key="opt.value" :value="opt.value">{{
                opt.label
              }}</a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 行业类型 -->
        <a-col :span="12">
          <a-form-item field="industry_type_id" label="行业类型">
            <a-select v-model="form.industry_type_id" placeholder="请选择行业类型" allow-clear>
              <a-option v-for="it in industryTypes" :key="it.id" :value="it.id">
                {{ it.name }}
              </a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 结算方式 -->
        <a-col :span="12">
          <a-form-item field="settlement_type" label="结算方式">
            <a-select v-model="form.settlement_type" placeholder="请选择" allow-clear>
              <a-option
                v-for="opt in SETTLEMENT_TYPE_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                >{{ opt.label }}</a-option
              >
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 是否房产客户 -->
        <a-col :span="12">
          <a-form-item field="is_real_estate" label="是否房产客户">
            <a-select v-model="form.is_real_estate" placeholder="请选择" allow-clear>
              <a-option :value="true">是</a-option>
              <a-option :value="false">否</a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 结算周期 -->
        <a-col :span="12">
          <a-form-item field="settlement_cycle" label="结算周期">
            <a-select v-model="form.settlement_cycle" placeholder="请选择" allow-clear>
              <a-option
                v-for="opt in SETTLEMENT_CYCLE_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                >{{ opt.label }}</a-option
              >
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 结算账户（代扣余额） -->
        <a-col :span="12">
          <a-form-item field="settlement_account_id" label="结算账户">
            <CustomerAutoComplete
              v-model="form.settlement_account_id"
              placeholder="留空使用自身余额"
              :width="'100%'"
            />
          </a-form-item>
        </a-col>
        <!-- 是否重点客户（开关按钮样式） -->
        <a-col :span="12">
          <a-form-item field="is_key_customer" label="是否重点客户">
            <a-switch v-model="form.is_key_customer" />
          </a-form-item>
        </a-col>
        <!-- 是否对账 -->
        <a-col :span="12">
          <a-form-item field="require_reconciliation" label="是否对账">
            <a-select v-model="form.require_reconciliation" placeholder="请选择">
              <a-option :value="true">是</a-option>
              <a-option :value="false">否</a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 运营经理 -->
        <a-col :span="12">
          <a-form-item field="manager_id" label="运营经理" :rules="managerRules">
            <a-select
              v-model="form.manager_id"
              placeholder="请选择"
              allow-clear
              :loading="managersLoading"
            >
              <a-option v-for="m in managers" :key="m.id" :value="m.id">
                {{ m.real_name || `#${m.id}` }}
              </a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 销售经理 -->
        <a-col :span="12">
          <a-form-item field="sales_manager_id" label="商务经理" :rules="salesManagerRules">
            <a-select
              v-model="form.sales_manager_id"
              placeholder="请选择"
              allow-clear
              :loading="managersLoading"
            >
              <a-option v-for="m in managers" :key="m.id" :value="m.id">
                {{ m.real_name || `#${m.id}` }}
              </a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 合作状态 -->
        <a-col :span="12">
          <a-form-item field="cooperation_status" label="合作状态">
            <a-select v-model="form.cooperation_status" placeholder="请选择" allow-clear>
              <a-option v-for="cs in cooperationStatuses" :key="cs.id" :value="cs.value">{{
                cs.name
              }}</a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- ERP 系统 -->
        <a-col :span="12">
          <a-form-item field="erp_system" label="ERP 系统">
            <a-select v-model="form.erp_system" placeholder="请选择" allow-clear>
              <a-option v-for="es in erpSystems" :key="es.value" :value="es.value">{{
                es.name
              }}</a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <!-- 备注 -->
        <a-col :span="24">
          <a-form-item field="notes" label="备注">
            <a-textarea
              v-model="form.notes"
              placeholder="请输入备注信息"
              :max-length="500"
              show-word-limit
              :auto-size="{ minRows: 2, maxRows: 4 }"
            />
          </a-form-item>
        </a-col>
      </a-row>
    </a-form>
  </a-modal>
</template>

<script setup lang="ts">
import { ref, reactive, computed, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import type { FieldRule, FormInstance } from '@arco-design/web-vue'
import type { IndustryType } from '@/types'
import { createCustomer } from '@/api/customers'
import CustomerAutoComplete from '@/components/CustomerAutoComplete.vue'
import { handleError } from '@/utils/errorHandler'
import {
  ACCOUNT_TYPE_OPTIONS,
  SETTLEMENT_TYPE_OPTIONS,
  SETTLEMENT_CYCLE_OPTIONS,
} from '@/constants/customerOptions'

const props = defineProps<{
  visible: boolean
  industryTypes: IndustryType[]
  managers: Array<{ id: number; real_name: string | null }>
  managersLoading?: boolean
  cooperationStatuses: Array<{ id: number; name: string; value: string }>
  erpSystems: Array<{ name: string; value: string }>
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  saved: []
}>()

const localVisible = computed({
  get: () => props.visible,
  set: (v: boolean) => emit('update:visible', v),
})

const formRef = ref<FormInstance>()
const loading = ref(false)

interface CreateForm {
  company_id: number | undefined
  name: string
  email: string
  account_type: string
  industry_type_id: number | undefined
  settlement_type: string
  is_real_estate: boolean | null
  settlement_cycle: string
  is_key_customer: boolean
  require_reconciliation: boolean
  manager_id: number | undefined
  sales_manager_id: number | undefined
  cooperation_status: string
  erp_system: string
  notes: string
  /** 结算账户客户 ID（代扣余额），undefined=用自身余额 */
  settlement_account_id: number | undefined
}

// 行业类型默认按名称匹配字典，字典 id 由后端自增，不能硬编码
const DEFAULT_INDUSTRY_NAME = '房产经纪'
const defaultIndustryTypeId = () =>
  props.industryTypes.find((it) => it.name === DEFAULT_INDUSTRY_NAME)?.id

// 默认值是否已落地：落地后用户清空/改选，字典刷新不得覆盖用户输入
let industryDefaultApplied = false

const createDefaultForm = (): CreateForm => ({
  company_id: undefined,
  name: '',
  email: '',
  // 业务默认值（2026-10-16）：正式账号/预付费/是房产客户/月结；行业类型默认房产经纪
  account_type: '正式账号',
  industry_type_id: defaultIndustryTypeId(),
  settlement_type: 'prepaid',
  is_real_estate: true,
  settlement_cycle: 'monthly',
  is_key_customer: false,
  require_reconciliation: false,
  manager_id: undefined,
  sales_manager_id: undefined,
  cooperation_status: '',
  erp_system: '',
  notes: '',
  settlement_account_id: undefined,
})

const form = reactive<CreateForm>(createDefaultForm())

// 开启对账后运营/商务经理必填
const managerRules = computed(() =>
  form.require_reconciliation ? [{ required: true, message: '开启对账后必填' }] : []
)

const salesManagerRules = computed(() =>
  form.require_reconciliation ? [{ required: true, message: '开启对账后必填' }] : []
)

const rules: Record<string, FieldRule[]> = {
  company_id: [{ required: true, message: '请输入客户ID' }],
  name: [{ required: true, message: '请输入客户名称' }],
  email: [
    {
      validator: (value: string, callback: (error?: string) => void) => {
        if (value && !/^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$/.test(value)) {
          callback('邮箱格式不正确')
        } else {
          callback()
        }
      },
    },
  ],
}

const resetForm = () => {
  Object.assign(form, createDefaultForm())
  // resetFields 会回填表单项首次挂载时的快照，行业默认值需在其后显式设置
  formRef.value?.resetFields()
  form.industry_type_id = defaultIndustryTypeId()
  industryDefaultApplied = form.industry_type_id !== undefined
}

// 弹框打开时重置表单
watch(
  () => props.visible,
  (val) => {
    if (val) resetForm()
  }
)

// 行业字典异步加载完成后补上默认值；默认值已落地或用户已有有效选择时不覆盖
watch(
  () => props.industryTypes,
  (types) => {
    if (!props.visible || industryDefaultApplied) return
    if (types.some((it) => it.id === form.industry_type_id)) {
      industryDefaultApplied = true
      return
    }
    form.industry_type_id = defaultIndustryTypeId()
    industryDefaultApplied = form.industry_type_id !== undefined
  }
)

const handleConfirm = async () => {
  const valid = await formRef.value?.validate()
  if (valid) return // 有校验错误

  loading.value = true
  try {
    // 构建提交数据，过滤空值
    const payload: Record<string, unknown> = {
      company_id: form.company_id,
      name: form.name,
    }
    if (form.email) payload.email = form.email
    if (form.account_type) payload.account_type = form.account_type
    if (form.industry_type_id) payload.industry_type_id = form.industry_type_id
    if (form.settlement_type) payload.settlement_type = form.settlement_type
    if (form.is_real_estate !== null) payload.is_real_estate = form.is_real_estate
    if (form.settlement_cycle) payload.settlement_cycle = form.settlement_cycle
    payload.is_key_customer = form.is_key_customer
    payload.require_reconciliation = form.require_reconciliation
    if (form.manager_id) payload.manager_id = form.manager_id
    if (form.sales_manager_id) payload.sales_manager_id = form.sales_manager_id
    if (form.cooperation_status) payload.cooperation_status = form.cooperation_status
    if (form.erp_system) payload.erp_system = form.erp_system
    if (form.notes) payload.notes = form.notes
    if (form.settlement_account_id) payload.settlement_account_id = form.settlement_account_id

    await createCustomer(payload as Parameters<typeof createCustomer>[0])
    Message.success('创建成功')
    localVisible.value = false
    emit('saved')
  } catch (error: unknown) {
    handleError(error, '创建客户失败')
  } finally {
    loading.value = false
  }
}

const handleCancel = () => {
  localVisible.value = false
}
</script>
