import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

export interface UserInfo {
  id: number
  username: string
  roles: string[]
  email?: string
  phone?: string
  avatar_url?: string
  real_name?: string
  last_login_at?: string
}

// 登录页「记住我」决定登录态介质：勾选 → localStorage（跨浏览器会话保留）；
// 否则 sessionStorage（关闭浏览器即失效）。两者互斥写入。
function readAuth(key: string): string | null {
  return localStorage.getItem(key) ?? sessionStorage.getItem(key)
}

function writeAuth(key: string, value: string, persist: boolean) {
  const target = persist ? localStorage : sessionStorage
  const stale = persist ? sessionStorage : localStorage
  target.setItem(key, value)
  stale.removeItem(key)
}

function removeAuth(key: string) {
  localStorage.removeItem(key)
  sessionStorage.removeItem(key)
}

export const useUserStore = defineStore('user', () => {
  const token = ref<string>('')
  const refreshToken = ref<string>('')
  const userInfo = ref<UserInfo | null>(null)
  const permissions = ref<Set<string>>(new Set())

  function setToken(newToken: string, newRefreshToken: string, persist = true) {
    token.value = newToken
    refreshToken.value = newRefreshToken
    writeAuth('access_token', newToken, persist)
    writeAuth('refresh_token', newRefreshToken, persist)
  }

  // 会话级登录（未勾选记住我）时，用户信息与权限也留在 sessionStorage，
  // 避免关闭浏览器后 localStorage 残留可读的用户资料
  function setUserInfo(info: UserInfo) {
    userInfo.value = info
    writeAuth('user_info', JSON.stringify(info), localStorage.getItem('access_token') !== null)
  }

  function setPermissions(perms: string[]) {
    permissions.value = new Set(perms)
    writeAuth(
      'user_permissions',
      JSON.stringify(perms),
      localStorage.getItem('access_token') !== null
    )
  }

  function hasPermission(code: string): boolean {
    // 超级管理员拥有所有权限
    if (userInfo.value?.roles.includes('超级管理员')) {
      return true
    }
    return permissions.value.has(code)
  }

  function logout() {
    token.value = ''
    refreshToken.value = ''
    userInfo.value = null
    permissions.value = new Set()
    removeAuth('access_token')
    removeAuth('refresh_token')
    removeAuth('user_permissions')
    removeAuth('user_info')
  }

  function initFromStorage() {
    const storedToken = readAuth('access_token')
    const storedRefresh = readAuth('refresh_token')
    const storedPerms = readAuth('user_permissions')
    const storedUserInfo = readAuth('user_info')
    if (storedToken) {
      token.value = storedToken
    }
    if (storedRefresh) {
      refreshToken.value = storedRefresh
    }
    if (storedPerms) {
      try {
        permissions.value = new Set(JSON.parse(storedPerms))
      } catch {
        permissions.value = new Set()
      }
    }
    if (storedUserInfo) {
      try {
        userInfo.value = JSON.parse(storedUserInfo)
      } catch {
        userInfo.value = null
      }
    }
  }

  /**
   * 解析 JWT token payload（不验证签名，仅读取内容）
   */
  function decodeJwtPayload(token: string): Record<string, unknown> | null {
    try {
      const parts = token.split('.')
      if (parts.length !== 3) return null
      const payload = JSON.parse(atob(parts[1]))
      return payload
    } catch {
      return null
    }
  }

  /**
   * 检查 access_token 是否已过期
   */
  function isTokenExpired(): boolean {
    if (!token.value) return true
    const payload = decodeJwtPayload(token.value)
    if (!payload) return true
    const exp = payload.exp as number | undefined
    if (!exp) return true
    // JWT exp 是秒级时间戳，Date.now() 是毫秒级
    return Date.now() >= exp * 1000
  }

  /**
   * 获取 access_token 剩余有效时间（毫秒）
   * 返回负数表示已过期
   */
  function getTokenRemainingTime(): number {
    if (!token.value) return 0
    const payload = decodeJwtPayload(token.value)
    if (!payload) return 0
    const exp = payload.exp as number | undefined
    if (!exp) return 0
    return exp * 1000 - Date.now()
  }

  /**
   * 获取 access_token 剩余有效时间（人类可读格式）
   */
  function getTokenRemainingTimeFormatted(): string {
    const ms = getTokenRemainingTime()
    if (ms <= 0) return '已过期'

    const totalSeconds = Math.floor(ms / 1000)
    const hours = Math.floor(totalSeconds / 3600)
    const minutes = Math.floor((totalSeconds % 3600) / 60)

    if (hours > 0) {
      return `${hours}小时${minutes}分钟`
    }
    if (minutes > 0) {
      return `${minutes}分钟`
    }
    return `${totalSeconds}秒`
  }

  const isSuperAdmin = computed(() => {
    return userInfo.value?.roles.includes('超级管理员') ?? false
  })

  return {
    token,
    refreshToken,
    userInfo,
    permissions,
    setToken,
    setUserInfo,
    setPermissions,
    hasPermission,
    logout,
    initFromStorage,
    isSuperAdmin,
    isTokenExpired,
    getTokenRemainingTime,
    getTokenRemainingTimeFormatted,
  }
})
