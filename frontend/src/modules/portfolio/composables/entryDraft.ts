import type { SecurityDTO } from '../../securities'
import type { PortfolioAccount, PortfolioEntryCreate } from '../types'
export const kinds = { DEPOSIT: '入金', WITHDRAWAL: '出金', BUY: '买入', SELL: '卖出', DIVIDEND: '分红', FEE: '费用', SPLIT: '拆并股' } as const
export type EntryKind = keyof typeof kinds
export const beijingNow = () => new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 16)
export function beijingDate(value: string) {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(value)) throw new Error('请输入北京时间。')
  const date = new Date(`${value}:00+08:00`)
  if (!Number.isFinite(date.getTime()) || date.getTime() > Date.now() || value.slice(0, 4) < '1900' || new Date(date.getTime() + 8 * 3600_000).toISOString().slice(0, 16) !== value) throw new Error('发生时间须为1900年起的有效北京时间，且不能晚于现在。')
  return date.toISOString()
}
export const newDraft = () => ({ kind: 'DEPOSIT' as EntryKind, occurred_at: beijingNow(), quantity: '', price: '', amount: '', fee: '0', tax: '0', split_new_shares: '', split_old_shares: '', note: '' })
export type EntryDraft = ReturnType<typeof newDraft>
export const decimal = /^(?:0|[1-9]\d{0,15})(?:\.\d{1,8})?$/
const splitShares = /^[1-9]\d{0,8}$/
export const units = (value: string) => { const [whole = '0', fraction = ''] = value.split('.'); return BigInt(whole) * 100000000n + BigInt(fraction.padEnd(8, '0')) }
export function entryPayload(draft: EntryDraft, security: SecurityDTO | null, account: PortfolioAccount, requestId: string): PortfolioEntryCreate {
  if (!account.is_active) throw new Error('账户已停用，请先启用账户。')
  const trade = draft.kind === 'BUY' || draft.kind === 'SELL'
  const split = draft.kind === 'SPLIT'
  const needsSecurity = trade || draft.kind === 'DIVIDEND' || split
  if (needsSecurity && !security) throw new Error('请搜索并选择证券。')
  if (needsSecurity && security?.currency !== account.currency) throw new Error('证券币种与账户币种不一致，请切换账户或证券。')
  if (needsSecurity && security?.status !== 'ACTIVE') throw new Error('请选择有效证券。')
  const occurredAt = beijingDate(draft.occurred_at)
  if (draft.note.trim().length > 500) throw new Error('备注最多500字。')
  if (split) {
    const newShares = draft.split_new_shares.trim(), oldShares = draft.split_old_shares.trim()
    if (!splitShares.test(newShares) || !splitShares.test(oldShares)) throw new Error('拆并股新股数与旧股数须为1至999999999的非零整数。')
    if (newShares === oldShares) throw new Error('新股数与旧股数不能相等。')
    if (!draft.note.trim()) throw new Error('拆并股必须填写事实来源备注。')
    return { request_id: requestId, kind: 'SPLIT', occurred_at: occurredAt, security_id: security!.id, quantity: '0', price: '0', amount: '0', fee: '0', tax: '0', note: draft.note.trim(), split_new_shares: newShares, split_old_shares: oldShares }
  }
  const quantity = trade ? draft.quantity.trim() : '0', price = trade ? draft.price.trim() : '0'
  const amount = trade ? '0' : draft.amount.trim()
  const fee = trade || draft.kind === 'DIVIDEND' ? draft.fee.trim() : '0', tax = trade || draft.kind === 'DIVIDEND' ? draft.tax.trim() : '0'
  for (const value of [quantity, price, amount, fee, tax]) if (!decimal.test(value)) throw new Error('金额与数量须为非负十进制数，整数最多16位、小数最多8位。')
  if (trade ? units(quantity) <= 0n || units(price) <= 0n : units(amount) <= 0n) throw new Error(trade ? '数量和成交价必须大于0。' : '金额必须大于0。')
  if (trade && security?.market !== 'US' && units(quantity) % 100000000n !== 0n) throw new Error('沪深京和港股数量须为整数股/份，不是手数。')
  if (draft.kind === 'DIVIDEND' && units(fee) + units(tax) > units(amount)) throw new Error('分红费用与税费合计不能超过分红金额。')
  return { request_id: requestId, kind: draft.kind, occurred_at: occurredAt, security_id: needsSecurity ? security!.id : null, quantity, price, amount, fee, tax, note: draft.note.trim() }
}
