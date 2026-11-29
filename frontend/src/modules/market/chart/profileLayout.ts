/**
 * 成交量分布的像素布局换算。
 *
 * 算法只产出价格档位，是否落在屏幕可见范围内由图表实例决定，
 * 因此这里用注入的 `toY(price)` 做「价格 → 像素」映射，自身不依赖图表对象，便于单测。
 */
import type { VolumeProfile } from './indicators'

export interface VolumeBlock {
  /** 档位在画布中的上边缘（px） */
  top: number
  /** 档位高度（px），已取绝对值，适配价格轴上下翻转 */
  height: number
  /** 条宽（px），与成交量相对最大档的比例成正比 */
  width: number
  /** 买方占比 0–1，用于红绿拼接 */
  buyRatio: number
  inValueArea: boolean
}

export interface VolumeGuide {
  y: number
  color: string
  label: string
}

export interface ProfileLayout {
  blocks: VolumeBlock[]
  guides: VolumeGuide[]
}

export interface LayoutOptions {
  /** 最大条宽（px），默认 88 */
  maxWidth?: number
  /** 价格坐标不可用（档位在可视区外）时的处理：默认跳过该档 */
  guideColor?: string
}

/**
 * 把成交量分布换算成可渲染的色块与参考线。
 *
 * `toY` 返回 null 表示该价格不在当前可见价格区间，直接跳过该档位——
 * 宁可少画一条，也不把价格硬塞到边缘造成误导。
 */
export function layoutVolumeProfile(
  profile: VolumeProfile,
  toY: (price: number) => number | null,
  options: LayoutOptions = {},
): ProfileLayout {
  const maxWidth = options.maxWidth ?? 88
  const guideColor = options.guideColor ?? '#f59e0b'
  const blocks: VolumeBlock[] = []
  const maximum = profile.maxBucketVolume > 0 ? profile.maxBucketVolume : 0
  if (maximum <= 0) return { blocks, guides: [] }

  for (const bucket of profile.buckets) {
    const top = toY(bucket.high)
    const bottom = toY(bucket.low)
    if (top == null || bottom == null) continue
    if (!Number.isFinite(top) || !Number.isFinite(bottom)) continue
    const height = Math.abs(bottom - top)
    if (height <= 0) continue
    blocks.push({
      top: Math.min(top, bottom),
      height,
      width: Math.max(2, Math.round((bucket.total / maximum) * maxWidth)),
      buyRatio: bucket.total > 0 ? bucket.buy / bucket.total : 0,
      inValueArea: bucket.inValueArea,
    })
  }

  const guides: VolumeGuide[] = []
  const poc = profile.buckets[profile.pocIndex]
  if (poc) {
    const y = toY((poc.low + poc.high) / 2)
    if (y != null && Number.isFinite(y)) guides.push({ y, color: guideColor, label: 'POC' })
  }
  for (const [price, label] of [
    [profile.vah, 'VAH'],
    [profile.val, 'VAL'],
  ] as const) {
    const y = toY(price)
    if (y != null && Number.isFinite(y)) guides.push({ y, color: guideColor, label })
  }
  return { blocks, guides }
}
