<template>
  <div class="backup-management">
    <PageHeader eyebrow="System" title="数据备份" subtitle="数据库定时备份、清理与恢复" />

    <a-alert type="warning" style="margin-bottom: 24px">
      恢复备份将覆盖整个数据库，属于破坏性操作。建议在低峰期执行，恢复完成后需重启服务以刷新数据库连接池。
    </a-alert>

    <!-- 定时备份配置 -->
    <a-card :bordered="false" style="margin-bottom: 24px">
      <template #title>
        <div class="card-header">
          <span>定时备份配置</span>
        </div>
      </template>

      <a-form :model="scheduleForm" layout="vertical" style="max-width: 480px">
        <a-form-item label="启用每日自动备份">
          <a-switch v-model="scheduleForm.enabled" />
        </a-form-item>
        <a-form-item label="备份时间（HH:MM，24小时制）">
          <a-input v-model="scheduleForm.backup_time" placeholder="02:00" allow-clear />
        </a-form-item>
        <a-form-item>
          <a-space>
            <a-button
              v-if="canManage"
              type="primary"
              :loading="savingSchedule"
              @click="handleSaveSchedule"
            >
              保存配置
            </a-button>
            <span v-if="schedule.next_run_time" class="next-run">
              下次执行时间：{{ schedule.next_run_time }}
            </span>
          </a-space>
        </a-form-item>
      </a-form>
    </a-card>

    <!-- 手动备份 -->
    <a-card :bordered="false" style="margin-bottom: 24px">
      <template #title>
        <div class="card-header">
          <span>备份操作</span>
        </div>
      </template>

      <a-alert type="info" style="margin-bottom: 16px">
        手动备份为异步任务，点击后立即返回，请在下方「任务记录」中查看执行进度与结果。
      </a-alert>

      <a-button
        v-if="canManage"
        type="primary"
        :loading="performing"
        :disabled="activeTask"
        @click="handlePerformConfirm"
      >
        立即备份
      </a-button>
    </a-card>

    <!-- 本地文件恢复 -->
    <a-card :bordered="false" style="margin-bottom: 24px">
      <template #title>
        <div class="card-header">
          <span>立即恢复（本地备份文件）</span>
        </div>
      </template>
      <a-alert type="warning" style="margin-bottom: 16px">
        上传从本系统下载的 .dump
        备份文件，检查通过后可覆盖当前数据库恢复。适用于服务异常时的手工恢复。
      </a-alert>
      <a-space direction="vertical" :size="12" style="width: 100%">
        <a-upload
          v-model:file-list="uploadFileList"
          :auto-upload="false"
          :limit="1"
          accept=".dump,.backup"
          :disabled="!canManage || activeTask"
          @change="handleUploadChange"
        >
          <template #upload-button>
            <a-button :disabled="!canManage || activeTask">选择本地备份文件</a-button>
          </template>
        </a-upload>
        <a-space>
          <a-button
            type="primary"
            :loading="uploading"
            :disabled="!canManage || activeTask || !selectedUploadFile"
            @click="handleUploadInspect"
          >
            上传并检查
          </a-button>
          <a-button
            status="danger"
            :disabled="!canManage || activeTask || !uploadInfo"
            @click="handleUploadRestore"
          >
            开始恢复
          </a-button>
        </a-space>
        <a-descriptions v-if="uploadInfo" :column="3" size="small" bordered>
          <a-descriptions-item label="文件">{{ uploadInfo.file_path }}</a-descriptions-item>
          <a-descriptions-item label="大小">
            {{ formatFileSize(uploadInfo.file_size_bytes) }}
          </a-descriptions-item>
          <a-descriptions-item label="包含数据表">
            {{ uploadInfo.table_count }} 张
          </a-descriptions-item>
        </a-descriptions>
      </a-space>
    </a-card>

    <!-- 任务记录 -->
    <a-card :bordered="false">
      <template #title>
        <div class="card-header">
          <span>任务记录</span>
        </div>
      </template>

      <div class="table-toolbar">
        <a-select
          v-model="taskTypeFilter"
          style="width: 160px"
          placeholder="任务类型"
          allow-clear
          @change="handleFilterChange"
        >
          <a-option value="daily_backup">每日备份</a-option>
          <a-option value="manual_backup">手动备份</a-option>
          <a-option value="cleanup">过期清理</a-option>
          <a-option value="restore">恢复</a-option>
          <a-option value="local_restore">本地恢复</a-option>
        </a-select>
        <a-button @click="fetchRecords">刷新</a-button>
      </div>

      <DataTable
        :columns="columns"
        :data="records as unknown as Record<string, unknown>[]"
        :loading="loading"
        :pagination="pagination"
        row-key="id"
        :scroll="{ x: 1038 }"
        :storage-key="'backups_table_columns'"
        @page-change="handlePageChange"
        @page-size-change="handlePageSizeChange"
      >
        <template #task_type="{ record }">
          {{
            TASK_TYPE_LABELS[record.task_type as keyof typeof TASK_TYPE_LABELS] || record.task_type
          }}
        </template>
        <template #status="{ record }">
          <a-tag :color="statusColor(record.status)">{{ statusText(record.status) }}</a-tag>
        </template>
        <template #backup_date="{ record }">
          {{ record.backup_date || '-' }}
        </template>
        <template #file_size_bytes="{ record }">
          {{ formatFileSize(record.file_size_bytes) }}
        </template>
        <template #duration_seconds="{ record }">
          {{ record.duration_seconds === null ? '-' : `${record.duration_seconds}s` }}
        </template>
        <template #operator_id="{ record }">
          <span v-if="record.operator_id === null">系统自动</span>
          <span v-else>{{ record.operator_name || '-' }}</span>
        </template>
        <template #retention_check_passed="{ record }">
          <span v-if="record.task_type !== 'cleanup'">-</span>
          <span v-else-if="record.retention_check_passed === null">-</span>
          <span v-else-if="record.retention_check_passed">校验通过</span>
          <span v-else style="color: var(--error)">校验未通过</span>
        </template>
        <template #deleted_count="{ record }">
          <span v-if="record.task_type !== 'cleanup'">-</span>
          <span v-else>{{ record.deleted_count }}</span>
        </template>
        <template #error_message="{ record }">
          <a-tooltip v-if="record.error_message" :content="record.error_message">
            <span class="error-text">{{ record.error_message }}</span>
          </a-tooltip>
          <span v-else>-</span>
        </template>
        <template #created_at="{ record }">
          {{ record.created_at || '-' }}
        </template>
        <template #action="{ record }">
          <a-space v-if="isRestorable(record)">
            <a-button type="text" size="small" @click="handleDownload(record)">下载</a-button>
            <a-button
              :disabled="activeTask"
              type="text"
              size="small"
              status="danger"
              @click="handleRestoreConfirm(record)"
            >
              恢复
            </a-button>
          </a-space>
          <span v-else>-</span>
        </template>
      </DataTable>
    </a-card>
  </div>
</template>

<script setup lang="ts">
import { computed, h, onMounted, onUnmounted, reactive, ref } from 'vue'
import PageHeader from '@/components/PageHeader.vue'
import DataTable, { type DataTableColumn } from '@/components/DataTable.vue'
import { Message, Modal, Input as AInput } from '@arco-design/web-vue'
import type { FileItem } from '@arco-design/web-vue'
import service from '@/api'
import { handleError } from '@/utils/errorHandler'
import { useUserStore } from '@/stores/user'
import type { ApiResponse } from '@/types'

interface BackupSchedule {
  task_name: string
  enabled: boolean
  backup_time: string
  next_run_time: string | null
  updated_at: string | null
}

interface BackupRecord {
  id: number
  task_type: string
  status: string
  file_path: string | null
  file_size_bytes: number | null
  backup_date: string | null
  retention_check_passed: boolean | null
  deleted_count: number
  duration_seconds: number | null
  error_message: string | null
  operator_id: number | null
  operator_name: string | null
  started_at: string | null
  completed_at: string | null
  created_at: string | null
}

interface RecordsData {
  list: BackupRecord[]
  pagination: { total: number; page: number; page_size: number }
  active: boolean
}

interface UploadInspectResult {
  file_path: string
  file_size_bytes: number
  table_count: number
}

const userStore = useUserStore()
const canManage = computed(() => userStore.hasPermission('system:database_backup'))

const TASK_TYPE_LABELS = {
  daily_backup: '每日备份',
  manual_backup: '手动备份',
  cleanup: '过期清理',
  restore: '恢复',
  local_restore: '本地恢复',
} as const

const STATUS_COLORS: Record<string, string> = {
  success: 'green',
  failed: 'red',
  running: 'blue',
  pending: 'gray',
}

const STATUS_TEXTS: Record<string, string> = {
  success: '成功',
  failed: '失败',
  running: '执行中',
  pending: '等待中',
}

const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/
const POLL_INTERVAL = 3000

const columns: DataTableColumn[] = [
  { key: 'id', title: 'ID', dataIndex: 'id', width: 56, defaultVisible: true },
  { key: 'task_type', title: '类型', slotName: 'task_type', width: 80, defaultVisible: true },
  { key: 'status', title: '状态', slotName: 'status', width: 82, defaultVisible: true },
  {
    key: 'backup_date',
    title: '备份日期',
    slotName: 'backup_date',
    width: 156,
    defaultVisible: true,
  },
  {
    key: 'file_size_bytes',
    title: '文件大小',
    slotName: 'file_size_bytes',
    width: 80,
    defaultVisible: true,
  },
  {
    key: 'duration_seconds',
    title: '耗时',
    slotName: 'duration_seconds',
    width: 56,
    defaultVisible: true,
  },
  {
    key: 'operator_id',
    title: '操作人',
    slotName: 'operator_id',
    width: 80,
    defaultVisible: true,
  },
  {
    key: 'retention_check_passed',
    title: '清理校验',
    slotName: 'retention_check_passed',
    width: 76,
    defaultVisible: true,
  },
  {
    key: 'deleted_count',
    title: '删除数',
    slotName: 'deleted_count',
    width: 64,
    defaultVisible: true,
  },
  {
    key: 'error_message',
    title: '错误信息',
    slotName: 'error_message',
    ellipsis: true,
    defaultVisible: true,
  },
  {
    key: 'created_at',
    title: '创建时间',
    slotName: 'created_at',
    width: 160,
    defaultVisible: true,
  },
  {
    key: 'action',
    title: '操作',
    slotName: 'action',
    fixed: 'right' as const,
    width: 128,
    defaultVisible: true,
  },
]

const loading = ref(false)
const performing = ref(false)
const savingSchedule = ref(false)
const activeTask = ref(false)

// 本地上传恢复
// 与后端 backup_upload_max_mb 一致；超过时在浏览器侧直接拦截，避免整包上传后
// 才被网关/框架 413（用户只能看到「请求失败」）
const UPLOAD_MAX_MB = 95
const UPLOAD_SUFFIXES = ['.dump', '.backup']
const uploadFileList = ref<FileItem[]>([])
const uploading = ref(false)
const uploadInfo = ref<UploadInspectResult | null>(null)
const selectedUploadFile = computed(() => uploadFileList.value[0]?.file ?? null)

const schedule = ref<BackupSchedule>({
  task_name: 'daily_backup',
  enabled: false,
  backup_time: '02:00',
  next_run_time: null,
  updated_at: null,
})
const scheduleForm = reactive({ enabled: false, backup_time: '02:00' })

const records = ref<BackupRecord[]>([])
const taskTypeFilter = ref<string | undefined>(undefined)
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)

// a-table 内置分页配置（透传给 DataTable）
const pagination = computed(() => ({
  current: currentPage.value,
  pageSize: pageSize.value,
  total: total.value,
  showTotal: true,
  showPageSize: true,
}))

let pollTimer: number | undefined

const statusColor = (status: string) => STATUS_COLORS[status] || 'gray'
const statusText = (status: string) => STATUS_TEXTS[status] || status

const isRestorable = (record: BackupRecord) =>
  (record.task_type === 'daily_backup' || record.task_type === 'manual_backup') &&
  record.status === 'success'

const formatFileSize = (bytes: number | null) => {
  if (bytes === null || bytes === undefined) return '-'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

// ---------- 数据拉取 ----------

const fetchSchedule = async () => {
  try {
    const res = (await service.get(
      '/system/backup/schedule'
    )) as unknown as ApiResponse<BackupSchedule>
    if (res.code === 0 && res.data) {
      schedule.value = res.data
      scheduleForm.enabled = res.data.enabled
      scheduleForm.backup_time = res.data.backup_time
    }
  } catch (error) {
    handleError(error, '获取备份配置失败')
  }
}

const fetchRecords = async () => {
  loading.value = true
  try {
    const res = (await service.get('/system/backup/records', {
      params: {
        page: currentPage.value,
        page_size: pageSize.value,
        ...(taskTypeFilter.value ? { task_type: taskTypeFilter.value } : {}),
      },
    })) as unknown as ApiResponse<RecordsData>
    if (res.code === 0 && res.data) {
      records.value = res.data.list
      total.value = res.data.pagination.total
      activeTask.value = res.data.active
    }
  } catch (error) {
    handleError(error, '获取任务记录失败')
  } finally {
    loading.value = false
  }
}

const startPolling = () => {
  if (pollTimer !== undefined) return
  pollTimer = window.setInterval(() => {
    void fetchRecords().then(() => {
      if (!activeTask.value) stopPolling()
    })
  }, POLL_INTERVAL)
}

const stopPolling = () => {
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
}

// ---------- 配置 ----------

const handleSaveSchedule = async () => {
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(scheduleForm.backup_time)) {
    Message.error('备份时间格式应为 HH:MM（24小时制），如 02:00')
    return
  }
  savingSchedule.value = true
  try {
    const res = (await service.put('/system/backup/schedule', {
      enabled: scheduleForm.enabled,
      backup_time: scheduleForm.backup_time,
    })) as unknown as ApiResponse<BackupSchedule>
    if (res.code === 0) {
      Message.success('配置已保存')
      await fetchSchedule()
    } else {
      Message.error(res.message || '配置保存失败')
    }
  } catch (error) {
    handleError(error, '配置保存失败')
  } finally {
    savingSchedule.value = false
  }
}

// ---------- 手动备份 ----------

const handlePerformConfirm = () => {
  Modal.confirm({
    title: '确认立即备份',
    content: '将立即执行一次全量数据库备份（pg_dump），耗时可能较长。确定继续？',
    okText: '立即备份',
    cancelText: '取消',
    onBeforeOk: async () => {
      performing.value = true
      try {
        const res = (await service.post<BackupRecord>(
          '/system/backup/perform'
        )) as unknown as ApiResponse<BackupRecord>
        if (res.code === 0) {
          Message.success('备份任务已创建')
          await fetchRecords()
          startPolling()
        } else {
          Message.error(res.message || '创建备份任务失败')
        }
      } catch (error) {
        handleError(error, '创建备份任务失败')
      } finally {
        performing.value = false
      }
      return true
    },
  })
}

// ---------- 下载 ----------

const handleDownload = async (record: BackupRecord) => {
  try {
    const response = await service.get(`/system/backup/records/${record.id}/download`, {
      responseType: 'blob',
    })
    const blob = new Blob([response.data])
    const url = window.URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = record.file_path || `backup_${record.backup_date || record.id}.dump`
    link.click()
    window.URL.revokeObjectURL(url)
  } catch (error) {
    handleError(error, '下载备份文件失败')
  }
}

// ---------- 恢复 ----------

const handleRestoreConfirm = (record: BackupRecord) => {
  let confirmDate = ''
  Modal.confirm({
    title: '确认恢复备份',
    content: () =>
      h('div', [
        h('p', { style: 'margin: 0 0 8px' }, '此操作将使用该备份覆盖整个数据库，且不可撤销。'),
        h('p', { style: 'margin: 0 0 8px' }, `请输入该备份的日期（${record.backup_date}）以确认：`),
        h(AInput, {
          placeholder: 'YYYY-MM-DD',
          allowClear: true,
          onInput: (val: string) => {
            confirmDate = val
          },
        }),
      ]),
    okText: '确认恢复',
    cancelText: '取消',
    okButtonProps: { status: 'danger' },
    onBeforeOk: async () => {
      if (!DATE_PATTERN.test(confirmDate)) {
        Message.error('请输入正确的备份日期（YYYY-MM-DD）')
        return false
      }
      if (confirmDate !== record.backup_date) {
        Message.error('输入日期与该备份日期不一致')
        return false
      }
      try {
        const res = (await service.post<BackupRecord>(
          `/system/backup/records/${record.id}/restore`,
          { confirm_date: confirmDate }
        )) as unknown as ApiResponse<BackupRecord>
        if (res.code === 0) {
          Message.success('恢复任务已创建')
          await fetchRecords()
          startPolling()
          return true
        }
        Message.error(res.message || '创建恢复任务失败')
        return false
      } catch (error) {
        handleError(error, '创建恢复任务失败')
        return false
      }
    },
  })
}

// ---------- 本地上传恢复 ----------

const handleUploadChange = () => {
  uploadInfo.value = null
}

const handleUploadInspect = async () => {
  const file = selectedUploadFile.value
  if (!file) {
    Message.warning('请先选择本地备份文件')
    return
  }
  if (!(file instanceof File)) {
    Message.warning('无法读取所选文件，请重新选择')
    return
  }
  const lowerName = file.name.toLowerCase()
  if (!UPLOAD_SUFFIXES.some((suffix) => lowerName.endsWith(suffix))) {
    Message.error('仅支持 .dump / .backup 格式的 PostgreSQL 备份文件')
    return
  }
  if (file.size > UPLOAD_MAX_MB * 1024 * 1024) {
    Message.error(`文件大小超过 ${UPLOAD_MAX_MB}MB 上限`)
    return
  }
  const formData = new FormData()
  formData.append('file', file)
  uploading.value = true
  try {
    const res = (await service.post<UploadInspectResult>('/system/backup/upload', formData, {
      timeout: 300000,
    })) as unknown as ApiResponse<UploadInspectResult>
    if (res.code === 0 && res.data) {
      uploadInfo.value = res.data
      Message.success('备份文件校验通过，可以开始恢复')
    } else {
      Message.error(res.message || '上传校验失败')
    }
  } catch (error) {
    handleError(error, '上传备份文件失败')
  } finally {
    uploading.value = false
  }
}

const handleUploadRestore = () => {
  const info = uploadInfo.value
  if (!info) return
  let confirmText = ''
  Modal.confirm({
    title: '确认用本地文件恢复',
    content: () =>
      h('div', [
        h('p', { style: 'margin: 0 0 8px' }, '此操作将用所选备份文件覆盖整个数据库，且不可撤销。'),
        h(
          'p',
          { style: 'margin: 0 0 8px' },
          `文件：${info.file_path}（包含 ${info.table_count} 张表）`
        ),
        h('p', { style: 'margin: 0 0 8px' }, '请输入「确认恢复」以继续：'),
        h(AInput, {
          placeholder: '确认恢复',
          allowClear: true,
          onInput: (val: string) => {
            confirmText = val
          },
        }),
      ]),
    okText: '确认恢复',
    cancelText: '取消',
    okButtonProps: { status: 'danger' },
    onBeforeOk: async () => {
      if (confirmText.trim() !== '确认恢复') {
        Message.error('请输入「确认恢复」')
        return false
      }
      try {
        const res = (await service.post<BackupRecord>('/system/backup/restore-upload', {
          file_path: info.file_path,
          confirm: '确认恢复',
        })) as unknown as ApiResponse<BackupRecord>
        if (res.code === 0) {
          Message.success('恢复任务已创建')
          uploadInfo.value = null
          uploadFileList.value = []
          await fetchRecords()
          startPolling()
          return true
        }
        Message.error(res.message || '创建恢复任务失败')
        return false
      } catch (error) {
        handleError(error, '创建恢复任务失败')
        return false
      }
    },
  })
}

// ---------- 分页 / 筛选 ----------

const handlePageChange = (page: number) => {
  currentPage.value = page
  void fetchRecords()
}

const handlePageSizeChange = (size: number) => {
  pageSize.value = size
  currentPage.value = 1
  void fetchRecords()
}

const handleFilterChange = () => {
  currentPage.value = 1
  void fetchRecords()
}

onMounted(() => {
  void fetchSchedule()
  void fetchRecords().then(() => {
    if (activeTask.value) startPolling()
  })
})

onUnmounted(() => {
  stopPolling()
})
</script>

<style scoped>
.backup-management {
  padding: 0;
}

.card-header {
  font-size: 16px;
  font-weight: 600;
}

.next-run {
  color: var(--muted);
  font-size: 13px;
}

.table-toolbar {
  display: flex;
  justify-content: space-between;
  margin-bottom: 16px;
}

.error-text {
  display: inline-block;
  max-width: 200px;
  overflow: hidden;
  color: var(--error);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
