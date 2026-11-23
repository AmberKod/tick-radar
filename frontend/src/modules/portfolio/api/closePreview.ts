import { apiPost, type RequestOptions } from '../../../shared/api/client'
import type { ClosePreviewRequest, ClosePreviewResponse } from '../types/closePreview'

export const queryClosePreview = (body: ClosePreviewRequest, options?: RequestOptions) =>
  apiPost<ClosePreviewResponse>('/portfolio/close-preview', body, options)
