import { afterEach, describe, expect, it, vi } from 'vitest'
import { getExchangeSecurities, registerExchangeSecurity, setExchangeSecurityStatus } from '../src/modules/exchange_quotes/registry'
import { setAccessToken } from '../src/shared/api/client'

afterEach(() => { vi.unstubAllGlobals(); setAccessToken('') })
describe('币股登记与清单HTTP契约', () => {
  it('主数据列表鉴权、market=CX与分页，登记仅发身份，停用仅发status', async () => {
    setAccessToken('synthetic-test-only')
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
    vi.stubGlobal('fetch', fetchMock)
    const signal = new AbortController().signal
    await getExchangeSecurities('测试', 2, { signal })
    await registerExchangeSecurity({ symbol: 'CX:BINANCE:PERP:QAUSDT', exchange: 'BINANCE', security_type: 'STOCK_PERP', name: '合成', underlying_symbol: null })
    await setExchangeSecurityStatus('00000000-0000-4000-8000-000000000001', 'INACTIVE')
    const first = fetchMock.mock.calls[0]!
    const query = new URL(String(first[0]), 'http://test').searchParams
    expect(query.get('market')).toBe('CX'); expect(query.get('page')).toBe('2'); expect(query.get('page_size')).toBe('20')
    expect(first[1].headers.Authorization).toBe('Bearer synthetic-test-only')
    expect(first[1].signal).toBeInstanceOf(AbortSignal)
    expect(fetchMock.mock.calls[1]![1].method).toBe('POST')
    expect(JSON.parse(fetchMock.mock.calls[1]![1].body)).not.toHaveProperty('asset_class')
    expect(JSON.parse(fetchMock.mock.calls[2]![1].body)).toEqual({ status: 'INACTIVE' })
    expect(fetchMock.mock.calls.every(([url]) => !String(url).includes('/market/') && !String(url).includes('/watchlists'))).toBe(true)
  })
})
