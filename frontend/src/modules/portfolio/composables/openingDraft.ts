// 期初建仓的本地校验与合计预估：口径与后端 opening.py 一致，但最终数字以服务端返回为准。
import type { SecurityDTO } from '../../securities'
import type { PortfolioAccount, PortfolioOpeningCreate } from '../types'
import { beijingDate, decimal, units } from './entryDraft'

export const OPENING_MAX_ROWS = 50
const SCALE = 100000000n

export type OpeningRow = {
  key: string
  security: SecurityDTO | null
  quantity: string
  price: string
  fee: string
  tax: string
}

export const newOpeningRow = (security: SecurityDTO): OpeningRow => ({
  key: crypto.randomUUID(),
  security,
  quantity: '',
  price: '',
  fee: '0',
  tax: '0',
})

const text = (value: bigint) => {
  const whole = value / SCALE
  const fraction = (value % SCALE).toString().padStart(8, '0')
  return `${whole}.${fraction}`
}

// 数量×成本价按 8 位小数向下取整，与账本入库精度一致。
const product = (quantity: string, price: string) => (units(quantity.trim()) * units(price.trim())) / SCALE

// 只校验字段格式（与账户无关），合计预估只统计能算的行。
function formatError(row: OpeningRow): string {
  const security = row.security
  if (!security) return '请选择证券。'
  const quantity = row.quantity.trim()
  if (!decimal.test(quantity)) return '数量须为非负十进制数，整数最多16位、小数最多8位。'
  if (units(quantity) <= 0n) return '数量必须大于0。'
  if (security.market !== 'US' && units(quantity) % SCALE !== 0n) return '沪深京和港股数量须为整数股/份，不是手数。'
  const price = row.price.trim()
  if (!decimal.test(price)) return '成本价须为非负十进制数，整数最多16位、小数最多8位。'
  if (units(price) <= 0n) return '成本价必须大于0。'
  for (const [label, value] of [['手续费', row.fee], ['税费', row.tax]] as const) {
    if (!decimal.test(value.trim())) return `${label}须为非负十进制数，整数最多16位、小数最多8位。`
  }
  return ''
}

export function openingRowError(row: OpeningRow, account: PortfolioAccount): string {
  const security = row.security
  if (security && security.currency !== account.currency) {
    return `证券币种为${security.currency}，与账户币种${account.currency}不一致。`
  }
  if (security && security.status !== 'ACTIVE') return '请选择有效证券。'
  return formatError(row)
}

export function openingPreview(rows: OpeningRow[], cash: string) {
  let cost = 0n
  let fee = 0n
  for (const row of rows) {
    if (formatError(row)) continue
    cost += product(row.quantity, row.price)
    fee += units(row.fee.trim() || '0') + units(row.tax.trim() || '0')
  }
  const cashValue = decimal.test(cash.trim()) ? units(cash.trim()) : 0n
  return { cost: text(cost), fee: text(fee), cash: text(cashValue), total: text(cost + fee + cashValue) }
}

export function openingPayload(
  rows: OpeningRow[],
  cash: string,
  occurredAt: string,
  note: string,
  account: PortfolioAccount,
  requestId: string,
): PortfolioOpeningCreate {
  if (!account.is_active) throw new Error('账户已停用，请先启用账户。')
  if (!rows.length) throw new Error('请至少添加一行持仓。')
  if (rows.length > OPENING_MAX_ROWS) throw new Error(`期初建仓最多${OPENING_MAX_ROWS}个标的，请分批或用 CSV 导入。`)
  const seen = new Set<string>()
  const positions = rows.map((row, index) => {
    const problem = openingRowError(row, account)
    if (problem) throw new Error(`第${index + 1}行：${problem}`)
    const security = row.security as SecurityDTO
    if (seen.has(security.id)) throw new Error(`第${index + 1}行：${security.symbol} 已在清单中，请合并为一行。`)
    seen.add(security.id)
    return {
      security_id: security.id,
      quantity: row.quantity.trim(),
      price: row.price.trim(),
      fee: row.fee.trim() || '0',
      tax: row.tax.trim() || '0',
    }
  })
  const cashText = cash.trim() || '0'
  if (!decimal.test(cashText)) throw new Error('期初现金须为非负十进制数，整数最多16位、小数最多8位。')
  if (note.trim().length > 500) throw new Error('备注最多500字。')
  return {
    request_id: requestId,
    occurred_at: beijingDate(occurredAt),
    cash: cashText,
    note: note.trim(),
    positions,
  }
}
