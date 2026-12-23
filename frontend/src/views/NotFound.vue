<template>
  <div class="not-found">
    <div class="code">404</div>
    <h1>页面不存在</h1>
    <p>您访问的页面可能已被移除或地址输入有误，请检查链接后重试。</p>
    <div class="actions">
      <a-button type="primary" @click="router.push('/')">返回首页</a-button>
      <a-button v-if="canGoBack" @click="router.back()">返回上一页</a-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useRouter } from 'vue-router'

const router = useRouter()
const canGoBack = window.history.length > 1
</script>

<style scoped>
.not-found {
  min-height: 60vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  text-align: center;
}

.code {
  font-size: 96px;
  font-weight: 700;
  line-height: 1;
  color: var(--primary);
}

h1 {
  margin: 0;
  font-size: 22px;
  color: var(--ink);
}

p {
  margin: 0;
  font-size: 14px;
  color: var(--muted);
}

.actions {
  display: flex;
  gap: 12px;
  margin-top: 12px;
}
</style>
