<template>
  <a-modal
    :visible="visible"
    :title="isEdit ? '编辑规则' : '新建规则'"
    :confirm-loading="modalLoading"
    width="600px"
    @update:visible="$emit('update:visible', $event)"
    @before-ok="handleSubmit"
  >
    <a-form :model="formData" layout="vertical">
      <a-form-item label="客户" :rules="[{ required: true, message: '请选择客户' }]">
        <CustomerAutoComplete
          v-model="formData.customer_id"
          :display-name="formData.customer_name"
          placeholder="请输入客户名称搜索"
          width="100%"
        />
      </a-form-item>
      <a-form-item label="计费类型" :rules="[{ required: true, message: '请选择计费类型' }]">
        <a-select
          v-model="formData.pricing_type"
          placeholder="请选择"
          @change="onPricingTypeChange"
        >
          <a-option value="fixed">定价结算</a-option>
          <a-option value="tiered">阶梯结算</a-option>
          <a-option value="package">包年结算</a-option>
        </a-select>
      </a-form-item>
      <a-row v-if="formData.pricing_type !== 'package'" :gutter="16">
        <a-col :span="12">
          <a-form-item label="设备类型" :rules="[{ required: true, message: '请选择设备类型' }]">
            <a-select v-model="formData.device_type" placeholder="请选择">
              <a-option value="X">X 系列</a-option>
              <a-option value="N">N 系列</a-option>
              <a-option value="L">L 系列</a-option>
            </a-select>
          </a-form-item>
        </a-col>
        <a-col :span="12">
          <a-form-item label="楼层类型" :rules="[{ required: true, message: '请选择楼层类型' }]">
            <a-select
              v-model="formData.layer_type"
              placeholder="请选择"
              @change="onLayerTypeChange"
            >
              <a-option value="single">单层</a-option>
              <a-option value="multi">多层</a-option>
              <a-option value="single_and_multi">单层+多层</a-option>
            </a-select>
          </a-form-item>
        </a-col>
      </a-row>

      <!-- 多层计费类型选择（仅 fixed + multi 时显示，single_and_multi 强制 unified 不显示） -->
      <a-form-item
        v-if="formData.pricing_type === 'fixed' && formData.layer_type === 'multi'"
        label="多层计费类型"
      >
        <a-radio-group
          v-model="formData.multi_floor_pricing_type"
          @change="onMultiFloorPricingTypeChange"
        >
          <a-radio value="unified">统一</a-radio>
          <a-radio value="incremental">递增</a-radio>
        </a-radio-group>
      </a-form-item>

      <!-- 定价结算 - 统一模式 -->
      <a-form-item
        v-if="formData.pricing_type === 'fixed' && showUnifiedPrice"
        label="单价"
        :rules="[{ required: true, message: '请输入单价' }]"
      >
        <a-input-number
          v-model="formData.unit_price"
          placeholder="请输入单价"
          :min="0"
          :precision="2"
          style="width: 100%"
        >
          <template #prefix>¥</template>
        </a-input-number>
      </a-form-item>

      <!-- 定价结算 - 递增模式：首层单价 + 其他层单价 -->
      <template v-if="formData.pricing_type === 'fixed' && showIncrementalPrice">
        <a-form-item label="单价（首层）" :rules="[{ required: true, message: '请输入首层单价' }]">
          <a-input-number
            v-model="formData.unit_price"
            placeholder="多层房源的首层单价"
            :min="0"
            :precision="2"
            style="width: 100%"
          >
            <template #prefix>¥</template>
          </a-input-number>
        </a-form-item>
        <a-form-item label="其他层单价" :rules="[{ required: true, message: '请输入其他层单价' }]">
          <a-input-number
            v-model="formData.additional_floor_price"
            placeholder="每多一层的额外计费价格"
            :min="0"
            :precision="2"
            style="width: 100%"
          >
            <template #prefix>¥</template>
          </a-input-number>
        </a-form-item>
        <div class="incremental-hint">
          递增计费示例：3层房源，单价5，其他层单价6 → 5×1 + 6×2 = 17元
        </div>
      </template>

      <!-- 阶梯结算 -->
      <div v-if="formData.pricing_type === 'tiered'" class="tier-editor">
        <div class="tier-editor-header">
          <span class="tier-editor-title">阶梯配置</span>
          <button type="button" class="btn primary tier-add-btn" @click="addTier">
            + 添加阶梯
          </button>
        </div>
        <div v-if="formData.tiers.length === 0" class="tier-empty">
          暂未配置阶梯，点击"添加阶梯"开始设置
        </div>
        <div v-for="(tier, idx) in formData.tiers" :key="idx" class="tier-item">
          <div class="tier-row">
            <div class="tier-field">
              <label class="tier-label">最小用量</label>
              <a-input-number v-model="tier.min" :min="0" :precision="0" style="width: 100%" />
              <button
                v-if="idx > 0"
                type="button"
                class="tier-auto-link"
                title="自动填充为上一阶梯最大值+1"
                @click="autoFillMin(idx)"
              >
                ↻ 接续上一阶梯
              </button>
            </div>
            <div class="tier-field">
              <label class="tier-label">最大用量</label>
              <a-input-number
                v-model="tier.max"
                :min="0"
                :precision="0"
                :disabled="tier.unlimited"
                style="width: 100%"
                @change="onTierMaxChange(idx)"
              />
            </div>
            <div class="tier-field tier-price-field">
              <label class="tier-label">单价</label>
              <a-input-number v-model="tier.price" :min="0" :precision="2" style="width: 100%">
                <template #prefix>¥</template>
              </a-input-number>
            </div>
            <div class="tier-field tier-unlimited-field">
              <a-checkbox v-model="tier.unlimited" @change="onTierUnlimitedChange(idx)">
                不限
              </a-checkbox>
            </div>
            <button
              v-if="formData.tiers.length > 1"
              type="button"
              class="tier-remove-btn"
              @click="removeTier(idx)"
            >
              ✕
            </button>
          </div>
          <div v-if="getTierError(idx)" class="tier-error">
            <span class="tier-error-icon">⚠</span>
            {{ getTierError(idx) }}
          </div>
        </div>

        <!-- 阶梯区间可视化 -->
        <div v-if="formData.tiers.length > 0" class="tier-coverage-bar">
          <div class="coverage-label">区间覆盖预览</div>
          <div class="coverage-track">
            <div
              v-for="(tier, idx) in formData.tiers"
              :key="idx"
              class="coverage-segment"
              :class="{
                'has-gap': getTierError(idx),
                'is-unlimited': tier.unlimited,
              }"
              :title="coverageLabel(tier, idx)"
            >
              <span class="coverage-range">{{
                tier.unlimited ? `${tier.min}+` : `${tier.min}~${tier.max ?? '?'}`
              }}</span>
              <span class="coverage-price">¥{{ tier.price ?? '-' }}</span>
            </div>
          </div>
          <div v-if="coverageGaps.length > 0" class="coverage-warnings">
            <span v-for="gap in coverageGaps" :key="gap" class="coverage-warning-item">
              ⚠ {{ gap }}
            </span>
          </div>
        </div>
      </div>

      <!-- 包年结算 -->
      <a-form-item
        v-if="formData.pricing_type === 'package'"
        label="套餐类型"
        :rules="[{ required: true, message: '请选择套餐类型' }]"
      >
        <a-select v-model="formData.package_type" placeholder="请选择套餐">
          <a-option
            v-for="plan in packagePlanOptions"
            :key="plan.package_type"
            :value="plan.package_type"
          >
            {{ plan.name }} ({{ plan.package_type }})
          </a-option>
        </a-select>
      </a-form-item>

      <!-- 包年套餐信息预览 -->
      <div
        v-if="formData.pricing_type === 'package' && selectedPackagePlan"
        class="package-info-preview"
      >
        <div class="info-row">
          <span class="info-label">年费：</span>
          <span class="info-value">¥{{ selectedPackagePlan.base_fee.toFixed(2) }}</span>
        </div>
        <div class="info-row">
          <span class="info-label">限量类型：</span>
          <span class="info-value">{{ selectedPackagePlan.is_unlimited ? '不限量' : '限量' }}</span>
        </div>
        <div v-if="!selectedPackagePlan.is_unlimited" class="info-row">
          <span class="info-label">限量数量：</span>
          <span class="info-value">{{ selectedPackagePlan.limit_count?.toLocaleString() }}</span>
        </div>
        <div
          v-if="
            !selectedPackagePlan.is_unlimited && selectedPackagePlan.over_limit_unit_price != null
          "
          class="info-row"
        >
          <span class="info-label">超额单价：</span>
          <span class="info-value"
            >¥{{ selectedPackagePlan.over_limit_unit_price.toFixed(2) }}</span
          >
        </div>
        <div
          v-if="!selectedPackagePlan.is_unlimited && selectedPackagePlan.limit_count"
          class="info-row"
        >
          <span class="info-label">单价（年费÷限量数）：</span>
          <span class="info-value"
            >¥{{
              (selectedPackagePlan.base_fee / selectedPackagePlan.limit_count).toFixed(2)
            }}</span
          >
        </div>
        <div v-if="selectedPackagePlan.is_unlimited" class="info-row">
          <span class="info-label">日费（年费÷365）：</span>
          <span class="info-value">¥{{ (selectedPackagePlan.base_fee / 365).toFixed(2) }}</span>
        </div>
      </div>

      <a-row :gutter="16">
        <a-col :span="12">
          <a-form-item label="生效日期" :rules="[{ required: true, message: '请选择生效日期' }]">
            <a-date-picker v-model="formData.effective_date" style="width: 100%" />
          </a-form-item>
        </a-col>
        <a-col :span="12">
          <a-form-item label="失效日期（可选）">
            <a-date-picker v-model="formData.expiry_date" style="width: 100%" />
          </a-form-item>
        </a-col>
      </a-row>
    </a-form>
  </a-modal>
</template>

<script setup lang="ts">
import { reactive, ref, watch, computed } from 'vue'
import { Message } from '@arco-design/web-vue'
import CustomerAutoComplete from '@/components/CustomerAutoComplete.vue'
import * as billingApi from '@/api/billing'
import { parseTiers } from '@/utils/tiers'

type PricingRule = billingApi.PricingRule

/** 编辑器内部的阶梯条目（在共享 Tier 基础上增加 unlimited 开关） */
interface EditorTier {
  min: number
  max: number | null
  price: number
  unlimited: boolean
}

const props = defineProps<{
  visible: boolean
  editData: PricingRule | null
  packagePlanOptions: billingApi.PackagePlan[]
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  saved: []
}>()

const isEdit = ref(false)
const modalLoading = ref(false)

const formData = reactive({
  id: null as number | null,
  customer_id: undefined as number | undefined,
  customer_name: '' as string,
  device_type: 'L',
  layer_type: 'single_and_multi' as 'single' | 'multi' | 'single_and_multi',
  pricing_type: 'fixed' as 'fixed' | 'tiered' | 'package',
  unit_price: undefined as number | undefined,
  additional_floor_price: undefined as number | undefined,
  multi_floor_pricing_type: 'unified' as 'unified' | 'incremental',
  tiers: [] as EditorTier[],
  package_type: undefined as string | undefined,
  effective_date: undefined as string | undefined,
  expiry_date: undefined as string | undefined,
})

// 计算属性：控制统一/递增模式的显示
const showUnifiedPrice = computed(() => {
  if (formData.pricing_type !== 'fixed') return false
  if (formData.layer_type === 'single') return true
  if (formData.layer_type === 'single_and_multi') return true
  if (formData.layer_type === 'multi' && formData.multi_floor_pricing_type === 'unified')
    return true
  return false
})

const showIncrementalPrice = computed(() => {
  if (formData.pricing_type !== 'fixed') return false
  if (formData.layer_type === 'multi' && formData.multi_floor_pricing_type === 'incremental')
    return true
  return false
})

// 选中包年套餐的详细信息（用于预览展示）
const selectedPackagePlan = computed(() => {
  if (formData.pricing_type !== 'package' || !formData.package_type) return null
  return props.packagePlanOptions.find((p) => p.package_type === formData.package_type) || null
})

// 监听 visible 变化，初始化表单数据
watch(
  () => props.visible,
  (val) => {
    if (val) {
      if (props.editData) {
        isEdit.value = true
        const record = props.editData
        Object.assign(formData, {
          id: record.id,
          customer_id: record.customer_id,
          customer_name: record.customer_name || '',
          device_type: record.device_type,
          layer_type: (record.layer_type as 'single' | 'multi' | 'single_and_multi') || 'single',
          pricing_type: record.pricing_type,
          unit_price: record.unit_price,
          additional_floor_price: record.additional_floor_price,
          multi_floor_pricing_type:
            (record.multi_floor_pricing_type as 'unified' | 'incremental') || 'unified',
          tiers: parseEditorTiers(record.tiers),
          package_type: record.package_type,
          effective_date: record.effective_date,
          expiry_date: record.expiry_date,
        })
      } else {
        isEdit.value = false
        Object.assign(formData, {
          id: null,
          customer_id: undefined,
          customer_name: '',
          device_type: 'L',
          layer_type: 'single_and_multi',
          pricing_type: 'fixed',
          unit_price: undefined,
          additional_floor_price: undefined,
          multi_floor_pricing_type: 'unified',
          tiers: [],
          package_type: undefined,
          effective_date: undefined,
          expiry_date: undefined,
        })
      }
    }
  }
)

// 楼层类型切换时，重置多层计费相关字段
const onLayerTypeChange = () => {
  if (formData.layer_type === 'single_and_multi') {
    // 强制 unified
    formData.multi_floor_pricing_type = 'unified'
    formData.additional_floor_price = undefined
  } else if (formData.layer_type === 'single') {
    formData.multi_floor_pricing_type = 'unified'
    formData.additional_floor_price = undefined
  }
  // multi 时保持当前 multi_floor_pricing_type
}

const onMultiFloorPricingTypeChange = () => {
  if (formData.multi_floor_pricing_type === 'unified') {
    formData.additional_floor_price = undefined
  }
}

/** 将共享 parseTiers 结果映射为编辑器可用的数组（补充 unlimited 开关） */
const parseEditorTiers = (raw: unknown): EditorTier[] =>
  parseTiers(raw).map((t) => ({
    min: t.min,
    max: t.max,
    price: t.price,
    unlimited: t.max == null,
  }))

// 阶梯编辑器操作
const addTier = () => {
  if (formData.tiers.length > 0) {
    const lastTier = formData.tiers[formData.tiers.length - 1]
    if (lastTier.unlimited) {
      Message.warning('上一阶梯的最大用量为"不限"，无法继续添加阶梯')
      return
    }
    if (lastTier.max == null) {
      Message.warning('请先完善上一阶梯的最大用量')
      return
    }
    const newMin = lastTier.max + 1
    formData.tiers.push({ min: newMin, max: null, price: 0, unlimited: true })
  } else {
    formData.tiers.push({ min: 0, max: null, price: 0, unlimited: true })
  }
}

const removeTier = (idx: number) => {
  formData.tiers.splice(idx, 1)
}

const onTierMaxChange = (idx: number) => {
  if (idx < formData.tiers.length - 1) {
    const currentMax = formData.tiers[idx].max
    if (currentMax != null) {
      formData.tiers[idx + 1].min = currentMax + 1
    }
  }
}

const autoFillMin = (idx: number) => {
  if (idx === 0) return
  const prevMax = formData.tiers[idx - 1].max
  if (prevMax != null) {
    formData.tiers[idx].min = prevMax + 1
  } else {
    Message.warning('上一阶梯尚未设置最大用量')
  }
}

const onTierUnlimitedChange = (idx: number) => {
  if (formData.tiers[idx].unlimited) {
    formData.tiers[idx].max = null
    if (idx < formData.tiers.length - 1) {
      Message.warning('"不限"为最高档，已自动删除后续阶梯')
      formData.tiers.splice(idx + 1)
    }
  } else if (formData.tiers[idx].max === null) {
    formData.tiers[idx].max = 0
  }
}

const getTierError = (idx: number): string => {
  const tier = formData.tiers[idx]
  if (!tier) return ''
  if (idx === 0 && tier.min !== 0) return '首阶梯最小用量必须为 0'
  if (idx > 0) {
    const prevTier = formData.tiers[idx - 1]
    if (prevTier) {
      const prevMax = prevTier.max
      if (prevMax != null && tier.min <= prevMax)
        return `最小用量必须大于上一阶梯最大用量（${prevMax}）`
      if (prevMax != null && tier.min > prevMax + 1)
        return `与上一阶梯存在间隙（${prevMax + 1} ~ ${tier.min - 1} 未覆盖），建议点击「自动」`
    }
  }
  if (!tier.unlimited && tier.max != null && tier.max === tier.min)
    return '最小用量与最大用量不能一致'
  if (!tier.unlimited && tier.max != null && tier.max < tier.min) return '最大用量必须大于最小用量'
  if (tier.unlimited && idx < formData.tiers.length - 1) return '只有最后一阶梯可设为「不限」'
  if (tier.price == null || tier.price < 0) return '请填写有效的单价'
  return ''
}

// 阶梯区间覆盖标签
const coverageLabel = (tier: EditorTier, idx: number): string => {
  const range = tier.unlimited ? `${tier.min}+` : `${tier.min} ~ ${tier.max ?? '?'}`
  return `阶梯${idx + 1}: ${range} → ¥${tier.price}`
}

// 检测阶梯间隙
const coverageGaps = computed((): string[] => {
  const gaps: string[] = []
  for (let i = 0; i < formData.tiers.length - 1; i++) {
    const cur = formData.tiers[i]
    const next = formData.tiers[i + 1]
    if (cur.unlimited) continue
    if (cur.max == null || next.min == null) continue
    if (next.min > cur.max + 1) {
      gaps.push(`阶梯${i + 1}与阶梯${i + 2}之间有未覆盖区间: ${cur.max + 1} ~ ${next.min - 1}`)
    }
  }
  return gaps
})

const onPricingTypeChange = (val: 'fixed' | 'tiered' | 'package') => {
  formData.tiers = []
  formData.package_type = undefined
  formData.unit_price = undefined
  formData.additional_floor_price = undefined
  // 从包年结算切换到其他类型时，恢复设备/楼层默认值
  if (val !== 'package') {
    formData.device_type = formData.device_type || 'L'
    formData.layer_type = formData.layer_type || 'single_and_multi'
  }
}

const handleSubmit = async () => {
  if (!formData.customer_id) {
    Message.warning('请选择客户')
    return false
  }
  if (!formData.effective_date) {
    Message.warning('请选择生效日期')
    return false
  }
  if (formData.pricing_type === 'package' && !formData.package_type) {
    Message.warning('请选择套餐类型')
    return false
  }

  modalLoading.value = true
  try {
    // 冲突检查：包年结算时只按客户+有效期检查，不传设备/楼层；
    // single_and_multi 时后端会检查两种类型
    const conflictRes = await billingApi.checkPricingRuleConflict({
      customer_id: formData.customer_id,
      pricing_type: formData.pricing_type,
      device_type: formData.pricing_type === 'package' ? undefined : formData.device_type,
      layer_type: formData.pricing_type === 'package' ? undefined : formData.layer_type,
      effective_date: formData.effective_date,
      expiry_date: formData.expiry_date,
      exclude_id: isEdit.value && formData.id ? formData.id : undefined,
    })

    if (conflictRes.data.has_conflict) {
      const conflictRules = conflictRes.data.conflicting_rules
      const conflictMsg = conflictRules
        .map(
          (r: billingApi.ConflictRule) =>
            `规则ID ${r.id}（${r.pricing_type}）：${r.effective_date} ~ ${r.expiry_date || '永久'}`
        )
        .join('\n')
      Message.error({ content: `有效期冲突，已存在以下规则：\n${conflictMsg}`, duration: 5000 })
      return false
    }

    const submitData: Partial<PricingRule> = {
      customer_id: formData.customer_id,
      pricing_type: formData.pricing_type,
      effective_date: formData.effective_date,
      expiry_date: formData.expiry_date || null,
    }

    // 包年结算不传设备/楼层，其余类型必传
    if (formData.pricing_type !== 'package') {
      submitData.device_type = formData.device_type
      submitData.layer_type = formData.layer_type
    }

    if (formData.pricing_type === 'fixed' && formData.unit_price) {
      submitData.unit_price = formData.unit_price
      // 多层递增模式：传递额外字段
      if (formData.layer_type === 'multi' && formData.multi_floor_pricing_type === 'incremental') {
        submitData.multi_floor_pricing_type = 'incremental'
        if (formData.additional_floor_price) {
          submitData.additional_floor_price = formData.additional_floor_price
        } else {
          Message.warning('请输入其他层单价')
          modalLoading.value = false
          return false
        }
      } else {
        submitData.multi_floor_pricing_type = 'unified'
      }
    } else if (formData.pricing_type === 'tiered') {
      if (formData.tiers.length === 0) {
        Message.warning('请至少添加一条阶梯配置')
        modalLoading.value = false
        return false
      }
      for (let i = 0; i < formData.tiers.length; i++) {
        const t = formData.tiers[i]
        if (t.min == null || t.price == null) {
          Message.warning(`第 ${i + 1} 条阶梯配置不完整`)
          modalLoading.value = false
          return false
        }
        const err = getTierError(i)
        if (err) {
          Message.warning(`第 ${i + 1} 条阶梯：${err}`)
          modalLoading.value = false
          return false
        }
      }
      submitData.tiers = formData.tiers.map((t) => ({
        min: t.min,
        max: t.unlimited ? null : t.max,
        price: t.price,
      }))
    } else if (formData.pricing_type === 'package' && formData.package_type) {
      submitData.package_type = formData.package_type
    }

    if (isEdit.value && formData.id) {
      await billingApi.updatePricingRule(formData.id, submitData)
      Message.success('更新成功')
    } else {
      await billingApi.createPricingRule(submitData)
      Message.success(
        formData.pricing_type !== 'package' && formData.layer_type === 'single_and_multi'
          ? '创建成功（已生成单层+多层两条规则）'
          : '创建成功'
      )
    }
    emit('saved')
    return true
  } catch (err: unknown) {
    Message.error((err as Error)?.message || '操作失败')
    return false
  } finally {
    modalLoading.value = false
  }
}
</script>

<style scoped>
.incremental-hint {
  font-size: 12px;
  color: #64748b;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 8px 12px;
  margin-bottom: 16px;
}

.tier-editor {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 16px;
  margin-bottom: 16px;
}

.tier-editor-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}

.tier-editor-title {
  font-weight: 600;
  font-size: 14px;
  color: #334155;
}

.tier-add-btn {
  font-size: 12px;
  padding: 4px 10px;
}

.tier-empty {
  text-align: center;
  color: #94a3b8;
  padding: 20px;
  font-size: 13px;
}

.tier-item {
  border-bottom: 1px solid #e2e8f0;
  padding: 10px 0;
}

.tier-item:last-child {
  border-bottom: none;
}

.tier-row {
  display: flex;
  gap: 10px;
  align-items: flex-end;
}

.tier-field {
  flex: 1;
  position: relative;
}

.tier-label {
  display: block;
  font-size: 11px;
  color: #64748b;
  margin-bottom: 4px;
}

.tier-auto-link {
  display: inline-block;
  font-size: 11px;
  color: #3b82f6;
  cursor: pointer;
  margin-top: 2px;
  white-space: nowrap;
  text-decoration: none;
  border: none;
  background: none;
  padding: 0;
}

.tier-auto-link:hover {
  text-decoration: underline;
}

.tier-price-field {
  flex: 0.8;
}

.tier-unlimited-field {
  flex: 0.5;
  padding-bottom: 6px;
}

.tier-remove-btn {
  flex: 0;
  background: none;
  border: none;
  color: #ef4444;
  cursor: pointer;
  font-size: 14px;
  padding: 4px 8px;
}

.tier-error {
  color: #ef4444;
  font-size: 12px;
  margin-top: 4px;
  display: flex;
  align-items: center;
  gap: 4px;
}

.tier-error-icon {
  font-size: 14px;
}

/* 阶梯区间可视化 */
.tier-coverage-bar {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed #cbd5e1;
}

.coverage-label {
  font-size: 11px;
  color: #64748b;
  font-weight: 600;
  margin-bottom: 6px;
}

.coverage-track {
  display: flex;
  gap: 2px;
  flex-wrap: wrap;
}

.coverage-segment {
  flex: 1;
  min-width: 80px;
  background: #e0f2fe;
  border: 1px solid #7dd3fc;
  border-radius: 6px;
  padding: 6px 8px;
  text-align: center;
  transition: all 0.2s;
}

.coverage-segment.has-gap {
  background: #fef3c7;
  border-color: #fbbf24;
}

.coverage-segment.is-unlimited {
  background: #ede9fe;
  border-color: #a78bfa;
}

.coverage-range {
  display: block;
  font-size: 11px;
  color: #334155;
  font-weight: 600;
}

.coverage-price {
  display: block;
  font-size: 12px;
  color: #1e40af;
  margin-top: 2px;
}

.coverage-warnings {
  margin-top: 8px;
}

.coverage-warning-item {
  display: block;
  font-size: 12px;
  color: #d97706;
  margin-top: 2px;
}

.btn {
  display: inline-block;
  padding: 6px 14px;
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 6px;
  background: var(--panel, #fff);
  color: var(--ink, #0f172a);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s;
}

.btn:hover {
  border-color: var(--primary, #1d4ed8);
  color: var(--primary, #1d4ed8);
}

.btn.primary {
  background: linear-gradient(135deg, #1d4ed8, #2563eb);
  border-color: #1d4ed8;
  color: #fff;
  box-shadow: 0 8px 20px rgba(29, 78, 216, 0.25);
}

.btn.primary:hover {
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  border-color: #2563eb;
  transform: translateY(-1px);
  box-shadow: 0 12px 28px rgba(29, 78, 216, 0.35);
}

.package-info-preview {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px 16px;
  margin-bottom: 16px;
  display: flex;
  flex-wrap: wrap;
  gap: 16px 24px;
}

.info-row {
  display: flex;
  align-items: center;
  gap: 4px;
}

.info-label {
  font-size: 12px;
  color: #64748b;
}

.info-value {
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
}
</style>
