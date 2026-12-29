<template>
  <a-modal
    v-model:visible="localVisible"
    title="批量设置等级"
    width="480px"
    :confirm-loading="loading"
    @ok="handleConfirm"
    @cancel="emit('update:visible', false)"
  >
    <a-form layout="vertical">
      <a-form-item label="设置规模等级">
        <a-select v-model="scaleLevel" placeholder="请选择等级" allow-clear>
          <a-option v-for="opt in SCALE_LEVEL_OPTIONS" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
      </a-form-item>
      <a-form-item label="设置消费等级">
        <a-select v-model="consumeLevel" placeholder="请选择等级" allow-clear>
          <a-option v-for="opt in CONSUME_LEVEL_OPTIONS" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
      </a-form-item>
      <a-form-item>
        <p class="hint-info">将应用到已选中的 {{ selectedCount }} 个客户</p>
      </a-form-item>
    </a-form>
  </a-modal>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { SCALE_LEVEL_OPTIONS, CONSUME_LEVEL_OPTIONS } from '@/constants/customerOptions'

const props = defineProps<{
  visible: boolean
  loading: boolean
  selectedCount: number
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  confirm: [data: { scale_level: string; consume_level: string }]
}>()

const localVisible = computed({
  get: () => props.visible,
  set: (v: boolean) => emit('update:visible', v),
})

const scaleLevel = ref('')
const consumeLevel = ref('')

watch(
  () => props.visible,
  (v) => {
    if (v) {
      scaleLevel.value = ''
      consumeLevel.value = ''
    }
  }
)

const handleConfirm = () => {
  emit('confirm', { scale_level: scaleLevel.value, consume_level: consumeLevel.value })
}
</script>

<style scoped>
.hint-info {
  font-size: 13px;
  color: var(--muted);
  margin: 0;
}
</style>
