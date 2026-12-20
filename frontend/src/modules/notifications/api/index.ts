import { apiGet, apiPost, apiPut, type RequestOptions } from '../../../shared/api/client'
import type { NotificationInboxPage, NotificationMessage, NotificationOutbox, NotificationOutboxPage, NotificationDeliveryList, NotificationTestRequest, NotificationChannels } from '../types'
const outbox = (id: string) => `/notifications/outbox/${encodeURIComponent(id)}`
export const getInbox = (page: number, unreadOnly: boolean, options?: RequestOptions) => apiGet<NotificationInboxPage>(`/notifications/inbox?page=${page}&page_size=20&unread_only=${unreadOnly}`, options)
export const markRead = (id: string, options?: RequestOptions) => apiPut<NotificationMessage>(`/notifications/inbox/${encodeURIComponent(id)}/read`, undefined, options)
export const markAllRead = (options?: RequestOptions) => apiPost<{ updated: number }>('/notifications/inbox/read-all', undefined, options)
export const getOutbox = (page: number, status: string, channel: string, options?: RequestOptions) => apiGet<NotificationOutboxPage>(`/notifications/outbox?page=${page}&page_size=20${status ? `&status=${encodeURIComponent(status)}` : ''}${channel ? `&channel=${encodeURIComponent(channel)}` : ''}`, options)
// 发送进度列表：支持自定义分页大小，供「发送进度」页签按最近消息实时轮询。
export const getOutboxProgress = (page: number, pageSize: number, status: string, channel: string, options?: RequestOptions) => apiGet<NotificationOutboxPage>(`/notifications/outbox?page=${page}&page_size=${pageSize}${status ? `&status=${encodeURIComponent(status)}` : ''}${channel ? `&channel=${encodeURIComponent(channel)}` : ''}`, options)
// 只返回各渠道是否已配置，不含地址或凭据。
export const getChannels = (options?: RequestOptions) => apiGet<NotificationChannels>('/notifications/channels', options)
export const getDeliveries = (id: string, options?: RequestOptions) => apiGet<NotificationDeliveryList>(`${outbox(id)}/deliveries`, options)
export const retryOutbox = (id: string, options?: RequestOptions) => apiPost<NotificationOutbox>(`${outbox(id)}/retry`, undefined, options)
export const testNotification = (body: NotificationTestRequest, options?: RequestOptions) => apiPost<NotificationOutbox>('/notifications/test', body, options)
