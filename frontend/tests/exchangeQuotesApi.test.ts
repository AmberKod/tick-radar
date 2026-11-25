import { afterEach, describe, expect, it, vi } from 'vitest'
import { setAccessToken } from '../src/shared/api/client'
import { getExchangeQuote, getExchangeQuotes, refreshExchangeQuotes } from '../src/modules/exchange_quotes/api'

afterEach(() => { vi.unstubAllGlobals(); setAccessToken('') })

describe('币股独立报价域 HTTP 契约', () => {
  it('单标的与批量只读查询走独立端点，不做市场端点回退', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
    vi.stubGlobal('fetch', fetchMock)
    await getExchangeQuote('CX:BINANCE:PERP:NVDAUSDT')
    await getExchangeQuotes(['CX:BINANCE:PERP:NVDAUSDT', 'CX:BITGET:PERP:NVDAUSDT'])
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/v1/exchange-quotes/quote?symbol=CX%3ABINANCE%3APERP%3ANVDAUSDT',
      '/api/v1/exchange-quotes/quotes?symbols=CX%3ABINANCE%3APERP%3ANVDAUSDT%2CCX%3ABITGET%3APERP%3ANVDAUSDT',
    ])
    expect(fetchMock.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true)
  })

  it('强制刷新是鉴权 POST /refresh，请求体只含 symbols', async () => {
    setAccessToken('synthetic-current-token')
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
    vi.stubGlobal('fetch', fetchMock)
    const symbols = ['CX:BITGET:PERP:NVDAUSDT']
    await refreshExchangeQuotes(symbols)
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/exchange-quotes/refresh', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ symbols }),
      headers: expect.objectContaining({ Authorization: 'Bearer synthetic-current-token' }),
    }))
  })

  it('只读查询携带可取消信号，页面退出可中止在途请求', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
    vi.stubGlobal('fetch', fetchMock)
    await getExchangeQuotes(['CX:BINANCE:PERP:NVDAUSDT'])
    expect(fetchMock.mock.calls[0]?.[1].signal).toBeInstanceOf(AbortSignal)
  })
})
