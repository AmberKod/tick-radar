import { apiGet, apiPost, type RequestOptions } from '../../../shared/api/client'
import type { ConsolidatedCurrency } from '../types/consolidated'
import type { SnapshotCreate, SnapshotPage, ObservationSnapshot, FxReferenceResponse } from '../types/snapshots'

export const getSnapshots = (currency: ConsolidatedCurrency, page = 1, options?: RequestOptions) => apiGet<SnapshotPage>(`/portfolio/snapshots?base_currency=${currency}&page=${page}&page_size=20`, options)
export const getSnapshot = (id: string, options?: RequestOptions) => apiGet<ObservationSnapshot>(`/portfolio/snapshots/${encodeURIComponent(id)}`, options)
export const createSnapshot = (body: SnapshotCreate, options?: RequestOptions) => apiPost<ObservationSnapshot>('/portfolio/snapshots', body, options)
export const archiveFxReference = (referenceDate: string, options?: RequestOptions) => apiPost<FxReferenceResponse>('/portfolio/fx/reference', { reference_date: referenceDate }, { ...options, timeoutMs: 12000 })
