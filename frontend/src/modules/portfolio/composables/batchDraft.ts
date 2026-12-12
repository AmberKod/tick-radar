// 批量记账的本地校验：逐行复用单笔入口的 entryPayload，只把 request_id 换成服务端派生。
import type { SecurityDTO } from '../../securities'
import type { EntryFields, PortfolioAccount, PortfolioBatchCreate } from '../types'
import { entryPayload, newDraft, type EntryKind } from './entryDraft'

export const BATCH_MAX_ROWS = 50
// 拆并股要填比例与来源备注，一行一件事，留在逐笔录入里做，不混进批量表格。
export const batchKinds: EntryKind[] = ['BUY', 'SELL', 'DEPOSIT', 'WITHDRAWAL', 'DIVIDEND', 'FEE']
export const needsSecurity = (kind: EntryKind) => kind === 'BUY' || kind === 'SELL' || kind === 'DIVIDEND'

export type BatchRow = {
  key: string
  kind: EntryKind
  security: SecurityDTO | null
  quantity: string
  price: string
  amount: string
  fee: string
  tax: string
  note: string
}

export const newBatchRow = (kind: EntryKind, security: SecurityDTO | null = null): BatchRow => ({
  key: crypto.randomUUID(),
  kind,
  security,
  quantity: '',
  price: '',
  amount: '',
  fee: '0',
  tax: '0',
  note: '',
})

export function batchPayload(
  rows: BatchRow[],
  occurredAt: string,
  account: PortfolioAccount,
  requestId: string,
): PortfolioBatchCreate {
  if (!rows.length) throw new Error('请至少添加一行流水。')
  if (rows.length > BATCH_MAX_ROWS) throw new Error(`一次最多提交${BATCH_MAX_ROWS}笔，请分批提交。`)
  const seen = new Set<string>()
  const entries = rows.map((row, index): EntryFields => {
    const draft = {
      ...newDraft(),
      kind: row.kind,
      occurred_at: occurredAt,
      quantity: row.quantity.trim(),
      price: row.price.trim(),
      amount: row.amount.trim(),
      fee: row.fee.trim() || '0',
      tax: row.tax.trim() || '0',
      note: row.note.trim(),
    }
    let payload
    try {
      payload = entryPayload(draft, row.security, account, crypto.randomUUID())
    } catch (cause) {
      throw new Error(`第${index + 1}行：${cause instanceof Error ? cause.message : '请检查录入信息。'}`)
    }
    // request_id 由服务端按序号派生，客户端不参与，避免逐行造ID。
    const fields = { ...payload } as EntryFields & { request_id?: string }
    delete fields.request_id
    const key = JSON.stringify(fields)
    if (seen.has(key)) throw new Error(`第${index + 1}行与前面某行完全重复；如为不同流水，请修正备注。`)
    seen.add(key)
    return fields as EntryFields
  })
  return { request_id: requestId, entries }
}
