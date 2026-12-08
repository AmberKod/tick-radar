export type DrawingTool = 'horizontal' | 'trendline' | 'rectangle' | 'measure' | 'fibonacci'
export type DrawingTime = string | number

export interface DrawingAnchor {
  time: DrawingTime
  price: number
}

export interface ChartDrawing {
  id: string
  tool: DrawingTool
  anchors: DrawingAnchor[]
  createdAt: number
  note?: string
  frozenStats?: {
    difference: string
    percent: string
    barCount: number
    volume: string
    direction: 'up' | 'down' | 'flat'
  }
}

const DRAWING_SCHEMA = 'tick-radar-chart-drawings/1'
const MAX_DRAWINGS = 500
const STORAGE_PREFIX = 'tick-radar:chart-drawings:v1:'
const DAY_TIME = /^\d{4}-\d{2}-\d{2}$/

function validTime(value: unknown): value is DrawingTime {
  return (typeof value === 'number' && Number.isFinite(value) && value > 0)
    || (typeof value === 'string' && DAY_TIME.test(value))
}

function expectedAnchors(tool: DrawingTool): number {
  return tool === 'horizontal' ? 1 : 2
}

function parseDrawing(value: unknown): ChartDrawing | null {
  if (!value || typeof value !== 'object') return null
  const candidate = value as Partial<ChartDrawing>
  if (typeof candidate.id !== 'string' || candidate.id.length < 1 || candidate.id.length > 100) return null
  if (!['horizontal', 'trendline', 'rectangle', 'measure', 'fibonacci'].includes(candidate.tool || '')) return null
  if (!Array.isArray(candidate.anchors) || candidate.anchors.length !== expectedAnchors(candidate.tool!)) return null
  const anchors: DrawingAnchor[] = []
  for (const anchor of candidate.anchors) {
    if (!anchor || !validTime(anchor.time) || typeof anchor.price !== 'number' || !Number.isFinite(anchor.price) || anchor.price <= 0) return null
    anchors.push({ time: anchor.time, price: anchor.price })
  }
  if (typeof candidate.createdAt !== 'number' || !Number.isFinite(candidate.createdAt) || candidate.createdAt < 0) return null
  if (candidate.note !== undefined && (typeof candidate.note !== 'string' || candidate.note.length > 200)) return null
  if (candidate.frozenStats !== undefined) {
    const stats = candidate.frozenStats
    if (!stats || typeof stats !== 'object'
      || typeof stats.difference !== 'string' || !Number.isFinite(Number(stats.difference))
      || typeof stats.percent !== 'string' || !Number.isFinite(Number(stats.percent.replace(/%$/, '')))
      || !Number.isInteger(stats.barCount) || stats.barCount < 1
      || typeof stats.volume !== 'string' || !/^\d+(?:\.\d+)?$/.test(stats.volume)
      || !['up', 'down', 'flat'].includes(stats.direction)) return null
  }
  return {
    id: candidate.id,
    tool: candidate.tool!,
    anchors,
    createdAt: candidate.createdAt,
    ...(candidate.note !== undefined ? { note: candidate.note } : {}),
    ...(candidate.frozenStats !== undefined ? { frozenStats: candidate.frozenStats } : {}),
  }
}

export function drawingStorageKey(symbol: string, period: 'day' | 'm15'): string | null {
  const normalized = symbol.trim().toUpperCase()
  if (!normalized || normalized.length > 40) return null
  return `${STORAGE_PREFIX}${encodeURIComponent(normalized)}:${period}`
}

export function parseDrawings(raw: string | null): ChartDrawing[] {
  if (!raw) return []
  try {
    const value = JSON.parse(raw) as { schema?: unknown; drawings?: unknown }
    if (value?.schema !== DRAWING_SCHEMA || !Array.isArray(value.drawings)) return []
    return value.drawings.slice(-MAX_DRAWINGS).map(parseDrawing).filter((item): item is ChartDrawing => item !== null)
  } catch {
    return []
  }
}

export function encodeDrawings(drawings: ChartDrawing[]): string {
  const valid = drawings.slice(-MAX_DRAWINGS).map(parseDrawing).filter((item): item is ChartDrawing => item !== null)
  return JSON.stringify({ schema: DRAWING_SCHEMA, drawings: valid })
}

function browserStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}

export function readDrawings(key: string | null, storage: Pick<Storage, 'getItem'> | null = browserStorage()): ChartDrawing[] {
  if (!key || !storage) return []
  try {
    return parseDrawings(storage.getItem(key))
  } catch {
    return []
  }
}

export function writeDrawings(
  key: string | null,
  drawings: ChartDrawing[],
  storage: Pick<Storage, 'setItem'> | null = browserStorage(),
): boolean {
  if (!key || !storage) return false
  try {
    storage.setItem(key, encodeDrawings(drawings))
    return true
  } catch {
    return false
  }
}

export function drawingAnchorCount(tool: DrawingTool): number {
  return expectedAnchors(tool)
}
