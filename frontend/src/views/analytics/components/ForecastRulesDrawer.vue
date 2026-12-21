<template>
  <a-drawer
    v-model:visible="visible"
    title="预测规则说明"
    width="560px"
    unmount-on-close
    :footer="false"
  >
    <div class="rules-content">
      <a-alert type="info">
        预测口径与「预测参数」中的单价矩阵联动；本页明细表、汇总卡片与趋势图共用以下规则。
      </a-alert>

      <section class="rule-section">
        <h4>1. 预测范围</h4>
        <ul>
          <li>
            仅「正式账号」客户参与预测（内部账号 / 客户测试账号排除）；粒度为客户 × 设备类型。
          </li>
          <li>休眠客户（基线窗口内无用量）保留 0 元行：计入总客户数，不计入活跃客户数。</li>
        </ul>
      </section>

      <section class="rule-section">
        <h4>2. 基准金额</h4>
        <ul>
          <li>基线月 = 最新完整自然月（CST）；当前月进行中时自动回退到上一月。</li>
          <li>取基线月及前 2 个完整月；月金额 = 有真实账单金额取账单，否则用量 × 单价。</li>
          <li>三个月按 3:2:1 加权平均（越近权重越大）；仅 1 个月有数据则保持该月金额。</li>
        </ul>
      </section>

      <section class="rule-section">
        <h4>3. 缺数据三级回退</h4>
        <ul>
          <li>窗口内该设备无用量 → 回退该客户自身近 12 个月的历史用量（同补齐口径）。</li>
          <li>仍无历史 → 冷启动：参考同设备 × 同消费等级客户的月均金额，逐级退到同设备均值。</li>
        </ul>
      </section>

      <section class="rule-section">
        <h4>4. 季节因子（同比）</h4>
        <ul>
          <li>看近 12 个完整月，≥6 个月有用量才生成因子。</li>
          <li>
            统一按「用量 × 单价」口径计算：单价在比值中约掉，只反映用量季节性，不受账单折扣影响。
          </li>
          <li>因子 = 该日历月补齐额 ÷ 可用月均值，限制在 0.5 ~ 2.0；无数据的月份因子为 1.0。</li>
          <li>按日历月复用：任何未来年份的同月使用同一因子。</li>
          <li>明细与汇总卡片取「所选月份」的因子（未选月份时为当前月）。</li>
        </ul>
      </section>

      <section class="rule-section">
        <h4>5. 离群上限</h4>
        <ul>
          <li>有真实账单金额的行不削顶（历史是事实）。</li>
          <li>
            纯估算 / 回退 / 冷启动行：超过同设备真实月金额 3×P95 时截断；设备无真实月时退估算 P95。
          </li>
        </ul>
      </section>

      <section class="rule-section">
        <h4>6. 结算兜底</h4>
        <p>
          从无消费记录但有已确认结算单的客户：用近 3
          月结算净额加权平均，设备类型显示「结算」，不乘季节因子。
        </p>
      </section>

      <section class="rule-section">
        <h4>7. 当月地板</h4>
        <p>当前月整月预测 ≥ 当月已发生额（汇总卡片与趋势图同规则）；选中历史月不做地板。</p>
      </section>

      <section class="rule-section">
        <h4>8. 明细表读法</h4>
        <ul>
          <li>
            预测金额 = 基准金额 × 所选月季节因子；估算月用量 = 基准金额 ÷ 单价（仅查看辅助）。
          </li>
          <li>
            方法标签：金额平均 / 金额保持 / 用量平均 / 用量保持 / 冷启动 / 离群截断 / 休眠 /
            结算平均；带「同比」后缀表示季节因子 ≠ 1。
          </li>
          <li>趋势图：过去月 = 实盘消费；未来月 = Σ(活跃客户基准 × 该月季节因子)。</li>
        </ul>
      </section>

      <section class="rule-section">
        <h4>9. 计算示例</h4>
        <a-collapse :bordered="false">
          <a-collapse-item key="example" header="展开查看一个完整算例">
            <p>
              某客户近 3 月用量 100 / 200 / 300 套（L 单价 14.5 元/套）→ 月金额 1450 / 2900 / 4350
              元 → 3:2:1 加权 = (4350×3 + 2900×2 + 1450×1) ÷ 6 = 3383.33 元。
            </p>
            <p>
              若该客户去年同月用量为可用月均的 1.85 倍 → 季节因子 1.85 → 该月预测 = 3383.33 × 1.85 ≈
              6246.15 元。
            </p>
          </a-collapse-item>
        </a-collapse>
      </section>
    </div>
  </a-drawer>
</template>

<script setup lang="ts">
const visible = defineModel<boolean>('visible', { default: false })
</script>

<style scoped>
.rules-content {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.rule-section h4 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
}
.rule-section ul {
  margin: 0;
  padding-left: 18px;
}
.rule-section li {
  margin-bottom: 4px;
  line-height: 1.7;
  color: var(--color-text-2);
}
.rule-section p {
  margin: 0 0 6px;
  line-height: 1.7;
  color: var(--color-text-2);
}
</style>
