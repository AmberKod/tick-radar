import { apiGet, apiPost, apiPut, type RequestOptions } from '../../../shared/api/client'
import type { components } from '../../../generated/api-schema'
import type { PortfolioAccount, PortfolioAccountCreate, PortfolioAccountUpdate, PortfolioBatchCreate, PortfolioBatchResult, PortfolioEntry, PortfolioEntryCreate, PortfolioEntryPage, PortfolioOpeningCreate, PortfolioOpeningResult, PortfolioReversalCreate, PortfolioSummary, PortfolioValuationResponse } from '../types'
type PortfolioCsvImportRequest = components['schemas']['PortfolioCsvImportRequest']
export type PortfolioCsvImportPreview = components['schemas']['PortfolioCsvImportPreview']
export type PortfolioCsvImportResult = components['schemas']['PortfolioCsvImportResult']
const root = '/portfolio/accounts'
const accountPath = (id: string) => `${root}/${encodeURIComponent(id)}`
export const getAccounts = (options?: RequestOptions) => apiGet<{ items: PortfolioAccount[] }>(root, options)
export const createAccount = (body: PortfolioAccountCreate, options?: RequestOptions) => apiPost<PortfolioAccount>(root, body, options)
export const updateAccount = (id: string, body: PortfolioAccountUpdate, options?: RequestOptions) => apiPut<PortfolioAccount>(accountPath(id), body, options)
export const getSummary = (id: string, options?: RequestOptions) => apiGet<PortfolioSummary>(`${accountPath(id)}/summary`, options)
export const getLedger = (id: string, page: number, options?: RequestOptions) => apiGet<PortfolioEntryPage>(`${accountPath(id)}/ledger?page=${page}&page_size=20`, options)
export const getValuation = (id: string, options?: RequestOptions) => apiGet<PortfolioValuationResponse>(`${accountPath(id)}/valuation`, options)
export const createEntry = (id: string, body: PortfolioEntryCreate, options?: RequestOptions) => apiPost<PortfolioEntry>(`${accountPath(id)}/entries`, body, options)
export const previewCsvImport = (id: string, body: PortfolioCsvImportRequest, options?: RequestOptions) => apiPost<PortfolioCsvImportPreview>(`${accountPath(id)}/entries/import/preview`, body, options)
export const commitCsvImport = (id: string, body: PortfolioCsvImportRequest, options?: RequestOptions) => apiPost<PortfolioCsvImportResult>(`${accountPath(id)}/entries/import`, body, options)
export const reverseEntry = (id: string, entry: string, body: PortfolioReversalCreate, options?: RequestOptions) => apiPost<PortfolioEntry>(`${accountPath(id)}/entries/${encodeURIComponent(entry)}/reverse`, body, options)
export const createBatchEntries = (id: string, body: PortfolioBatchCreate, options?: RequestOptions) => apiPost<PortfolioBatchResult>(`${accountPath(id)}/entries/batch`, body, options)
export const createOpening = (id: string, body: PortfolioOpeningCreate, options?: RequestOptions) => apiPost<PortfolioOpeningResult>(`${accountPath(id)}/opening`, body, options)
