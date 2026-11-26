/** CX 私有主数据入口；只登记身份，不验证挂牌，不加入股票自选、不启用告警。
 * 独立类型镜像避免夹带并行生成物；全套接口均需内存 Bearer Token。
 */
import { apiGet, apiPost, apiPut, type RequestOptions } from '../../shared/api/client'
import type { ExchangeAssetClass, Product, Venue } from './types'

export interface ExchangeSecurity {
  id: string
  symbol: string
  market: 'CX'
  exchange: Venue
  security_type: 'STOCK_PERP' | 'TOKEN_SPOT'
  asset_class: ExchangeAssetClass
  name: string
  currency: 'USD'
  settle_asset: 'USDT'
  venue_symbol: string
  underlying_symbol: string | null
  source: 'EXCHANGE_MANUAL'
  status: 'ACTIVE' | 'INACTIVE'
}
export interface ExchangeSecurityPage {
  items: ExchangeSecurity[]
  total: number
  page: number
  page_size: number
}
export interface ExchangeRegistrationDraft {
  venue: Venue
  product: Product
  venueSymbol: string
  name: string
  underlyingSymbol: string
}
export interface ExchangeRegistrationBody {
  symbol: string
  exchange: Venue
  security_type: 'STOCK_PERP' | 'TOKEN_SPOT'
  name: string
  underlying_symbol: string | null
}
export const emptyRegistration = (): ExchangeRegistrationDraft => ({
  venue: 'BINANCE', product: 'PERP', venueSymbol: '', name: '', underlyingSymbol: '',
})
export function registrationBody(draft: ExchangeRegistrationDraft): ExchangeRegistrationBody {
  if (!['BINANCE', 'BITGET'].includes(draft.venue) || !['PERP', 'SPOT'].includes(draft.product)) {
    throw new Error('请选择已支持的场所和产品。')
  }
  const venueSymbol = draft.venueSymbol.trim().toUpperCase()
  const symbol = `CX:${draft.venue}:${draft.product}:${venueSymbol}`
  if (!/^[A-Z0-9]{2,40}$/.test(venueSymbol)) throw new Error('平台原始符号只允许大写字母和数字，至少 2 位。')
  // 主数据 symbol 列固定40字符；公共查询格式更宽，登记不得超出数据库契约。
  if (symbol.length > 40) throw new Error('标准代码总长不能超过 40 字符，请缩短平台原始符号。')
  const name = draft.name.trim()
  if (!name || name.length > 120) throw new Error('请输入 1–120 字符的名称。')
  const underlying = draft.underlyingSymbol.trim().toUpperCase()
  if (underlying && (underlying.length > 64 || !/^(CN:\d{6}|HK:\d{5}|US:[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*)$/.test(underlying))) {
    throw new Error('对应正股须为 CN:六位代码、HK:五位代码或 US:ticker；也可留空。')
  }
  return {
    symbol, exchange: draft.venue, security_type: draft.product === 'PERP' ? 'STOCK_PERP' : 'TOKEN_SPOT',
    name, underlying_symbol: underlying || null,
  }
}
/** 防御异常响应串记录；没有可核对的身份时，不让它进入观察按钮。 */
export function isExchangeSecurity(row: ExchangeSecurity): boolean {
  const match = /^CX:(BINANCE|BITGET):(PERP|SPOT):([A-Z0-9]{2,40})$/.exec(row.symbol)
  return !!match && row.market === 'CX' && row.exchange === match[1]
    && row.venue_symbol === match[3] && row.source === 'EXCHANGE_MANUAL'
    && (match[2] === 'PERP' ? row.security_type === 'STOCK_PERP' && row.asset_class === 'EXCHANGE_DERIVATIVE'
      : row.security_type === 'TOKEN_SPOT' && row.asset_class === 'TOKENIZED_EQUITY')
    && ['ACTIVE', 'INACTIVE'].includes(row.status)
}
export function getExchangeSecurities(q = '', page = 1, options?: RequestOptions) {
  const params = new URLSearchParams({ q, market: 'CX', page: String(page), page_size: '20' })
  return apiGet<ExchangeSecurityPage>(`/securities?${params}`, options)
}
export const registerExchangeSecurity = (body: ExchangeRegistrationBody, options?: RequestOptions) =>
  apiPost<ExchangeSecurity>('/securities', body, options)
export const setExchangeSecurityStatus = (id: string, status: 'ACTIVE' | 'INACTIVE', options?: RequestOptions) =>
  apiPut<ExchangeSecurity>(`/securities/${encodeURIComponent(id)}`, { status }, options)
