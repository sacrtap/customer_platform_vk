import { describe, it, expect } from 'vitest'
import { getErrorCategory, getUserFriendlyMessage, ErrorCategory } from '../errorHandler'

describe('getErrorCategory', () => {
  it('should return SUCCESS for code 0', () => {
    expect(getErrorCategory(0)).toBe(ErrorCategory.SUCCESS)
  })

  it('should return CLIENT_ERROR for 4xxxx codes', () => {
    expect(getErrorCategory(40001)).toBe(ErrorCategory.CLIENT_ERROR)
    expect(getErrorCategory(40002)).toBe(ErrorCategory.CLIENT_ERROR)
  })

  it('should return AUTH_ERROR for 401xx codes', () => {
    expect(getErrorCategory(40101)).toBe(ErrorCategory.AUTH_ERROR)
    expect(getErrorCategory(40102)).toBe(ErrorCategory.AUTH_ERROR)
  })

  it('should return FORBIDDEN_ERROR for 403xx codes', () => {
    expect(getErrorCategory(40301)).toBe(ErrorCategory.FORBIDDEN_ERROR)
  })

  it('should return NOT_FOUND_ERROR for 404xx codes', () => {
    expect(getErrorCategory(40401)).toBe(ErrorCategory.NOT_FOUND_ERROR)
  })

  it('should return SERVER_ERROR for 5xxxx codes', () => {
    expect(getErrorCategory(50000)).toBe(ErrorCategory.SERVER_ERROR)
    expect(getErrorCategory(50001)).toBe(ErrorCategory.SERVER_ERROR)
  })

  it('should return SERVER_ERROR for unknown codes', () => {
    expect(getErrorCategory(99999)).toBe(ErrorCategory.SERVER_ERROR)
  })

  // 回归守护（2026-12-02）：后端历史接口直接返回裸 HTTP 状态码。
  // 旧实现把裸 400 归为 SERVER_ERROR，用户只能看到「系统繁忙」，
  // 真实原因（如「文件类型验证失败」）被吞掉。
  it('should map bare HTTP status codes to matching categories', () => {
    expect(getErrorCategory(400)).toBe(ErrorCategory.CLIENT_ERROR)
    expect(getErrorCategory(401)).toBe(ErrorCategory.AUTH_ERROR)
    expect(getErrorCategory(403)).toBe(ErrorCategory.FORBIDDEN_ERROR)
    expect(getErrorCategory(404)).toBe(ErrorCategory.NOT_FOUND_ERROR)
    expect(getErrorCategory(422)).toBe(ErrorCategory.BUSINESS_ERROR)
    expect(getErrorCategory(500)).toBe(ErrorCategory.SERVER_ERROR)
    expect(getErrorCategory(503)).toBe(ErrorCategory.SERVER_ERROR)
  })
})

describe('getUserFriendlyMessage', () => {
  it('should return backend message for CLIENT_ERROR', () => {
    const msg = getUserFriendlyMessage(40001, '参数不能为空')
    expect(msg).toBe('参数不能为空')
  })

  it('should return default message for CLIENT_ERROR without backend message', () => {
    const msg = getUserFriendlyMessage(40001, '')
    expect(msg).toBe('请求参数有误，请检查后重试')
  })

  it('should return backend message for AUTH_ERROR', () => {
    const msg = getUserFriendlyMessage(40101, 'Token 无效')
    expect(msg).toBe('Token 无效')
  })

  it('should return default message for AUTH_ERROR without backend message', () => {
    const msg = getUserFriendlyMessage(40101, '')
    expect(msg).toBe('登录已过期，请重新登录')
  })

  it('should return fixed message for FORBIDDEN_ERROR', () => {
    const msg = getUserFriendlyMessage(40301, '权限不足')
    expect(msg).toBe('您没有执行此操作的权限')
  })

  it('should prefer backend message for NOT_FOUND_ERROR', () => {
    expect(getUserFriendlyMessage(40401, '客户不存在')).toBe('客户不存在')
    expect(getUserFriendlyMessage(40401, '')).toBe('请求的资源不存在')
  })

  it('should expose backend message for bare 400 (file validation)', () => {
    const msg = getUserFriendlyMessage(
      400,
      '文件类型验证失败：文件扩展名 (.xlsx) 与内容类型 (application/vnd.ms-excel) 不匹配'
    )
    expect(msg).toContain('文件类型验证失败')
  })

  it('should return fixed message for SERVER_ERROR', () => {
    const msg = getUserFriendlyMessage(50000, '内部错误')
    expect(msg).toBe('系统繁忙，请稍后重试')
  })
})
