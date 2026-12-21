<script setup lang="ts">
import { computed, ref, watchEffect } from "vue";

defineProps<{ label: string }>();

const scrollBody = ref<HTMLElement | null>(null);
const maxScroll = ref(0);
const scrollPosition = ref(0);
const overflowing = computed(() => maxScroll.value > 0);

watchEffect(
  (onCleanup) => {
    const body = scrollBody.value;
    if (!body) return;
    const update = () => {
      maxScroll.value = body.scrollWidth - body.clientWidth;
      scrollPosition.value = body.scrollLeft;
    };
    const observer = new ResizeObserver(update);
    observer.observe(body);
    if (body.firstElementChild) observer.observe(body.firstElementChild);
    update();
    onCleanup(() => observer.disconnect());
  },
  { flush: "post" },
);

function scrollFromTop(event: Event) {
  const control = event.target as HTMLInputElement;
  if (scrollBody.value) scrollBody.value.scrollLeft = control.valueAsNumber;
}

function syncTop() {
  if (scrollBody.value) scrollPosition.value = scrollBody.value.scrollLeft;
}
</script>

<template>
  <div class="meeting-table-frame">
    <div v-show="overflowing" class="meeting-table-top-scroll">
      <input
        type="range"
        :aria-label="label + '横向滚动条'"
        min="0"
        :max="maxScroll"
        :value="scrollPosition"
        @input="scrollFromTop"
      />
    </div>
    <div
      ref="scrollBody"
      class="meeting-table-body"
      :class="{ 'is-overflowing': overflowing }"
      role="region"
      :aria-label="label"
      :tabindex="overflowing ? 0 : undefined"
      @scroll.passive="syncTop"
    >
      <slot />
    </div>
  </div>
</template>

<style scoped>
.meeting-table-frame {
  min-width: 0;
  padding: 0 18px 12px;
}
.meeting-table-top-scroll {
  position: sticky;
  top: var(--meeting-scroll-top, 68px);
  z-index: 12;
  padding-block: 3px;
  background: var(--surface, #fff);
}
.meeting-table-top-scroll input {
  appearance: none;
  display: block;
  width: 100%;
  height: 18px;
  margin: 0;
  border-radius: 5px;
  background: #e9edf2;
  cursor: ew-resize;
}
.meeting-table-top-scroll input::-webkit-slider-thumb {
  appearance: none;
  width: 44px;
  height: 14px;
  border-radius: 4px;
  background: #65758c;
}
.meeting-table-top-scroll input::-moz-range-thumb {
  width: 44px;
  height: 14px;
  border: 0;
  border-radius: 4px;
  background: #65758c;
}
.meeting-table-body.is-overflowing {
  overflow-x: auto;
}
.meeting-table-top-scroll input:focus-visible,
.meeting-table-body:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: -2px;
}
@media (max-width: 767px) {
  .meeting-table-frame {
    padding-inline: 12px;
  }
}
</style>
