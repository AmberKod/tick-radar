<script setup lang="ts">
/**
 * 成交量分布覆盖层（VPVR）。
 *
 * 只做渲染：价格档位的像素位置全部由父组件用图表实例换算好后传入，
 * 因此本组件不持有图表引用，也不参与任何行情口径判断。
 */
import type { VolumeBlock, VolumeGuide } from '../chart/profileLayout'

withDefaults(
  defineProps<{
    blocks: VolumeBlock[]
    guides: VolumeGuide[]
    /** 右侧价格轴占位，避免覆盖层压住刻度 */
    axisWidth?: number
    /** 最大条宽（px） */
    maxWidth?: number
  }>(),
  { axisWidth: 60, maxWidth: 88 },
)
</script>

<template>
  <div class="vp-overlay" :style="{ right: `${axisWidth + 4}px` }" aria-hidden="true">
    <div
      v-for="(block, index) in blocks"
      :key="`vp-${index}`"
      class="vp-row"
      :class="{ 'is-outside': !block.inValueArea }"
      :style="{
        top: `${block.top}px`,
        height: `${Math.max(1, block.height - 1)}px`,
        width: `${Math.max(2, block.width)}px`,
        background: `linear-gradient(to right, #dc2626 ${(block.buyRatio * 100).toFixed(1)}%, #15803d ${(block.buyRatio * 100).toFixed(1)}%)`,
      }"
    />
    <div
      v-for="guide in guides"
      :key="`vg-${guide.label}`"
      class="vp-guide"
      :style="{ top: `${guide.y}px`, borderColor: guide.color, color: guide.color }"
    >
      <span>{{ guide.label }}</span>
    </div>
  </div>
</template>

<style scoped>
.vp-overlay {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 92px;
  pointer-events: none;
  z-index: 3;
  overflow: hidden;
}
.vp-row {
  position: absolute;
  right: 0;
  border-radius: 1px;
  opacity: 0.55;
}
.vp-row.is-outside {
  opacity: 0.2;
}
.vp-guide {
  position: absolute;
  right: 0;
  width: 100%;
  border-top: 1px dashed;
  font-size: 10px;
  line-height: 1;
  display: flex;
  justify-content: flex-end;
}
.vp-guide span {
  background: rgba(255, 255, 255, 0.82);
  padding: 0 2px;
  border-radius: 2px;
  transform: translateY(-6px);
}
/* 窄屏下价格轴与分布图本身就很拥挤，隐藏文字标签只保留色块与虚线。 */
@media (max-width: 520px) {
  .vp-overlay { width: 52px; }
  .vp-guide span { display: none; }
}
</style>
