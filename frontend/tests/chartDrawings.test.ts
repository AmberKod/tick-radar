import { describe, expect, it } from 'vitest'
import {
  drawingStorageKey,
  encodeDrawings,
  parseDrawings,
  readDrawings,
  writeDrawings,
  type ChartDrawing,
} from '../src/modules/market/chart/drawings'

const valid: ChartDrawing[] = [
  { id: 'h1', tool: 'horizontal', anchors: [{ time: '2026-12-01', price: 100 }], createdAt: 1 },
  { id: 't1', tool: 'trendline', anchors: [{ time: '2026-12-01', price: 100 }, { time: '2026-12-02', price: 110 }], createdAt: 2 },
  { id: 'r1', tool: 'rectangle', anchors: [{ time: 1796169600, price: 90 }, { time: 1796256000, price: 105 }], createdAt: 3 },
  { id: 'm1', tool: 'measure', anchors: [{ time: 1796169600, price: 100 }, { time: 1796256000, price: 105 }], createdAt: 4 },
  { id: 'f1', tool: 'fibonacci', anchors: [{ time: 1796169600, price: 100 }, { time: 1796256000, price: 120 }], createdAt: 5 },
]

function memoryStorage() {
  const values = new Map<string, string>()
  return {
    values,
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value) },
  }
}

describe('K线个人手绘存储', () => {
  it('按证券和周期隔离 localStorage 键', () => {
    expect(drawingStorageKey('us:aapl', 'day')).toBe(drawingStorageKey('US:AAPL', 'day'))
    expect(drawingStorageKey('US:AAPL', 'day')).not.toBe(drawingStorageKey('US:AAPL', 'm15'))
    expect(drawingStorageKey('', 'day')).toBeNull()
  })

  it('安全写入并读取三类标注，浏览器存储不可用时返回失败而不抛错', () => {
    const storage = memoryStorage()
    const key = drawingStorageKey('US:AAPL', 'day')!
    expect(writeDrawings(key, valid, storage)).toBe(true)
    expect(readDrawings(key, storage)).toEqual(valid)
    expect(writeDrawings(key, valid, { setItem: () => { throw new Error('quota') } })).toBe(false)
  })

  it('畸形 JSON、未知版本和非法图元会安全丢弃', () => {
    expect(parseDrawings('{')).toEqual([])
    expect(parseDrawings(JSON.stringify({ schema: 'other', drawings: valid }))).toEqual([])
    const raw = JSON.stringify({ schema: 'tick-radar-chart-drawings/1', drawings: [
      valid[0],
      { ...valid[0], id: 'bad-price', anchors: [{ time: '2026-12-01', price: Number.NaN }] },
      { ...valid[0], id: 'bad-time', anchors: [{ time: 'not-a-date', price: 1 }] },
      { ...valid[0], id: 'bad-count', anchors: [] },
      { ...valid[1], id: 'bad-tool', tool: 'unsupported' },
    ] })
    expect(parseDrawings(raw)).toEqual([valid[0]])
  })

  it('加载时限制到最近500个标注，不无限读取本地数据', () => {
    const large = Array.from({ length: 503 }, (_, index) => ({
      ...valid[0]!, id: `h-${index}`, createdAt: index,
    }))
    expect(parseDrawings(encodeDrawings(large))).toHaveLength(500)
    expect(parseDrawings(encodeDrawings(large))[0]?.id).toBe('h-3')
  })
})
