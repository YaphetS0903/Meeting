<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import { state } from "../api/client";

const route = useRoute();
const router = useRouter();
const desktopLink = computed(() =>
  state.desktopUrl
    ? `${state.desktopUrl}/meetings/${encodeURIComponent(String(route.params.id))}`
    : "",
);
</script>

<template>
  <div class="m-page-sub">
    <header class="m-sticky-header-white">
      <div class="m-header-bar">
        <button type="button" class="m-back-btn" @click="router.back()">
          ‹ 返回
        </button>
        <h1 class="m-header-title">企业微信待办</h1>
      </div>
    </header>
    <section class="m-section">
      <div class="m-card">
        <p>任务单提醒和原生待办统一由电脑版企微应用处理。</p>
        <p class="m-muted">
          手机版应用仅用于身份登录，您可在此查看和处理系统任务。
        </p>
        <a v-if="desktopLink" :href="desktopLink" class="m-btn m-btn-primary"
          >查看会议任务单（电脑版）</a
        >
      </div>
    </section>
  </div>
</template>
