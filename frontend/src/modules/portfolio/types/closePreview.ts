import type { components } from '../../../generated/api-schema'

export type ClosePreviewRequest = components['schemas']['ClosePreviewRequest']
export type ClosePreviewResponse = components['schemas']['ClosePreviewResponse']
export type ClosePreviewExchange = ClosePreviewResponse['exchange']
export type ClosePreviewStatus = ClosePreviewResponse['status']
