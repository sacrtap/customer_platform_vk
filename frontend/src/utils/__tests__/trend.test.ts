import { describe, expect, it } from 'vitest'
import { aggregateMonthly, movingAverage } from '../trend'

describe('aggregateMonthly', () => {
  it('同月多天求和并按月份升序', () => {
    const result = aggregateMonthly([
      { date: '2026-10-01', cost: 10, order_count: 1 },
      { date: '2026-09-30', cost: 5, order_count: 2 },
      { date: '2026-10-02', cost: 20, order_count: 3 },
    ])
    expect(result).toEqual([
      { date: '2026-09', cost: 5, order_count: 2 },
      { date: '2026-10', cost: 30, order_count: 4 },
    ])
  })

  it('跨月边界分属不同月份', () => {
    const result = aggregateMonthly([
      { date: '2026-09-30', cost: 1, order_count: 1 },
      { date: '2026-10-01', cost: 2, order_count: 2 },
    ])
    expect(result.map((r) => r.date)).toEqual(['2026-09', '2026-10'])
  })

  it('跳过无日期行，空输入返回空数组', () => {
    expect(aggregateMonthly([])).toEqual([])
    expect(aggregateMonthly([{ date: null, cost: 9, order_count: 9 }])).toEqual([])
  })
})

describe('movingAverage', () => {
  it('空数组返回空数组', () => {
    expect(movingAverage([], 7)).toEqual([])
  })

  it('单点返回自身', () => {
    expect(movingAverage([5], 7)).toEqual([5])
  })

  it('窗口不足时对已有前缀求均值', () => {
    expect(movingAverage([1, 2, 3], 2)).toEqual([1, 1.5, 2.5])
  })

  it('窗口为 1 时等于原序列', () => {
    expect(movingAverage([1, 2, 3], 1)).toEqual([1, 2, 3])
  })

  it('长序列按窗口滚动', () => {
    expect(movingAverage([1, 2, 3, 4, 5, 6, 7, 8], 3)).toEqual([1, 1.5, 2, 3, 4, 5, 6, 7])
  })
})
