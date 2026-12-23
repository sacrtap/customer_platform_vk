import api from './index'
import { fetchExport, fetchImportTemplate, importFile } from './_excel'

/** 用户接口类型定义 */
export interface User {
  id: number
  username: string
  email: string
  real_name?: string
  is_active: boolean
  is_system: boolean
  roles?: Array<{ id: number; name: string }>
  created_at: string
}

/** 用户列表请求参数 */
export interface GetUsersParams {
  page?: number
  page_size?: number
  keyword?: string
}

/** 创建用户请求数据 */
export interface CreateUserData {
  username: string
  password: string
  email?: string
  real_name?: string
}

/** 更新用户请求数据 */
export interface UpdateUserData {
  email?: string
  real_name?: string
  is_active?: boolean
}

/** 角色接口类型定义 */
export interface Role {
  id: number
  name: string
  description?: string
}

/**
 * 获取用户列表
 * @param params - 查询参数
 * @returns API 响应
 */
export function getUsers(params?: GetUsersParams) {
  return api.get('/users', { params })
}

/**
 * 获取用户详情
 * @param id - 用户 ID
 * @returns API 响应
 */
export function getUser(id: number) {
  return api.get(`/users/${id}`)
}

/**
 * 创建用户
 * @param data - 用户数据
 * @returns API 响应
 */
export function createUser(data: CreateUserData) {
  return api.post('/users', data)
}

/**
 * 更新用户信息
 * @param id - 用户 ID
 * @param data - 更新数据
 * @returns API 响应
 */
export function updateUser(id: number, data: UpdateUserData) {
  return api.put(`/users/${id}`, data)
}

/**
 * 删除用户
 * @param id - 用户 ID
 * @returns API 响应
 */
export function deleteUser(id: number) {
  return api.delete(`/users/${id}`)
}

/**
 * 获取用户角色
 * @param id - 用户 ID
 * @returns API 响应
 */
export function getUserRoles(id: number) {
  return api.get(`/users/${id}/roles`)
}

/**
 * 为用户分配角色
 * @param id - 用户 ID
 * @param roleIds - 角色 ID 列表
 * @returns API 响应
 */
export function assignUserRoles(id: number, roleIds: number[]) {
  return api.post(`/users/${id}/roles`, { role_ids: roleIds })
}

/**
 * 重置用户密码
 * @param id - 用户 ID
 * @param newPassword - 新密码
 * @returns API 响应
 */
export function resetPassword(id: number, newPassword: string) {
  return api.post(`/users/${id}/reset-password`, { new_password: newPassword })
}

/** /users/options 下拉项（后端返回 {list, total, page, page_size}） */
export interface ManagerOption {
  id: number
  username: string
  real_name: string | null
  is_active: boolean
}

export interface ManagerOptionsResponse {
  list: ManagerOption[]
  total: number
  page: number
  page_size: number
}

/**
 * 获取运营经理列表（所有活跃用户）
 * 使用轻量 /users/options 接口，仅需登录即可访问，
 * 避免非 admin 角色因缺 users:view 权限而拿不到经理列表（显示 #id 的问题）。
 * @returns 分页结构响应（列表在 res.data.list）
 */
export function getManagers(params?: { page?: number; page_size?: number }) {
  // 不传 page_size：/users/options 默认一次拉取全部经理（page_size=2000）
  // 后端已读请求参数并带上限保护；此处若透传 page_size=100 反而拿不全经理下拉
  return api.get<ManagerOptionsResponse>('/users/options', { params })
}

/** 个人信息数据类型 */
export interface UserProfile {
  id: number
  username: string
  email: string | null
  phone: string | null
  avatar_url: string | null
  real_name: string | null
  last_login_at: string | null
  roles: string[]
}

/** 更新个人信息请求数据 */
export interface UpdateProfileData {
  email?: string
  phone?: string
  avatar_url?: string
  real_name?: string
}

/** 修改密码请求数据 */
export interface ChangePasswordData {
  current_password: string
  new_password: string
}

/**
 * 获取当前用户个人信息
 */
export function getProfile() {
  return api.get('/users/profile')
}

/**
 * 更新当前用户个人信息
 */
export function updateProfile(data: UpdateProfileData) {
  return api.put('/users/profile', data)
}

/**
 * 修改当前用户密码
 */
export function changePassword(data: ChangePasswordData) {
  return api.put('/users/password', data)
}

/**
 * 上传用户头像
 */
export function uploadAvatar(file: File) {
  const formData = new FormData()
  formData.append('file', file)
  return api.post('/users/avatar', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  })
}

/**
 * 批量导入用户（dryRun=true 为预检查，不落库）
 */
export function importUsers(file: File, dryRun = false) {
  return importFile(`/users/import${dryRun ? '?dry_run=true' : ''}`, file)
}

/** 下载用户导入模板 */
export function fetchUserTemplate() {
  return fetchImportTemplate('/users/import-template')
}

/** 导出用户列表请求参数（按当前筛选条件；分页参数由后端固定为全量上限 5 万条） */
export interface ExportUsersParams {
  keyword?: string
}

/** 导出用户列表（按当前筛选条件，后端剔除分页参数，上限 5 万条） */
export function exportUsers(params?: ExportUsersParams) {
  return fetchExport('/users/export', params)
}
