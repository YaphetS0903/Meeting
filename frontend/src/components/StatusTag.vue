<script setup lang="ts">
defineProps<{ value: string }>();
</script>
<template>
  <span
    class="status-tag"
    :class="{
      'is-success': ['已完成', '关闭', '已关闭'].includes(value),
      'is-danger': ['未完成', '到期未验证'].includes(value),
      'is-muted': value === '不统计',
    }"
    >{{ value }}</span
  >
</template>
