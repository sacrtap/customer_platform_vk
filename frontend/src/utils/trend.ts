/** 消耗趋势聚合与平滑（纯函数，便于单测） */

export interface TrendRow {
  /** 本地日期串：按天为 YYYY-MM-DD，按月聚合后为 YYYY-MM */
  date: string | null
  cost: number
  order_count: number
}

/** 按自然月聚合：同月求和、按月份升序；跳过无日期行 */
export function aggregateMonthly(rows: TrendRow[]): TrendRow[] {
  const buckets = new Map<string, TrendRow>()
  for (const row of rows) {
    if (!row.date) continue
    const month = row.date.slice(0, 7)
    const bucket = buckets.get(month)
    if (bucket) {
      bucket.cost += row.cost
      bucket.order_count += row.order_count
    } else {
      buckets.set(month, { date: month, cost: row.cost, order_count: row.order_count })
    }
  }
  return Array.from(buckets.values()).sort((a, b) => String(a.date).localeCompare(String(b.date)))
}

/** 移动平均：窗口不足时对已有前缀求均值，返回与输入等长的数组 */
export function movingAverage(values: number[], window: number): number[] {
  return values.map((_, i) => {
    const slice = values.slice(Math.max(0, i - window + 1), i + 1)
    return slice.reduce((sum, v) => sum + v, 0) / slice.length
  })
}
