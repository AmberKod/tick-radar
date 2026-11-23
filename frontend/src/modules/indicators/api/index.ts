import { apiDelete, apiGet, apiPost, apiPut, type RequestOptions } from '../../../shared/api/client'
import type { IndicatorProfile, IndicatorProfileCreate, IndicatorProfileUpdate, IndicatorProfileList, ProfileContext, ProfileDefault, ProfileDefaultSet, ProfileDefaultClear, ProfileRevision, ProfileRevisionPage } from '../types'

const path = '/indicators/profiles'
export const listProfiles = (options?: RequestOptions) => apiGet<IndicatorProfileList>(path, options)
export const getProfile = (id: string, options?: RequestOptions) => apiGet<IndicatorProfile>(`${path}/${encodeURIComponent(id)}`, options)
export const createProfile = (data: IndicatorProfileCreate, options?: RequestOptions) => apiPost<IndicatorProfile>(path, data, options)
export const updateProfile = (id: string, data: IndicatorProfileUpdate, options?: RequestOptions) => apiPut<IndicatorProfile>(`${path}/${encodeURIComponent(id)}`, data, options)
export const deleteProfile = (id: string, version: number, options?: RequestOptions) => apiDelete(`${path}/${encodeURIComponent(id)}?version=${version}`, options)

const defaultPath = '/indicators/profile-default'
export const getProfileDefault = (context: ProfileContext, options?: RequestOptions) => apiGet<ProfileDefault>(`${defaultPath}?${new URLSearchParams(context)}`, options)
export const setProfileDefault = (data: ProfileDefaultSet, options?: RequestOptions) => apiPut<ProfileDefault>(defaultPath, data, options)
export const clearProfileDefault = (data: ProfileDefaultClear, options?: RequestOptions) => apiPost<ProfileDefault>(`${defaultPath}/clear`, data, options)
export const listProfileVersions = (id: string, page = 1, pageSize = 20, options?: RequestOptions) => apiGet<ProfileRevisionPage>(`${path}/${encodeURIComponent(id)}/versions?page=${page}&page_size=${pageSize}`, options)
export const getProfileVersion = (id: string, version: number, options?: RequestOptions) => apiGet<ProfileRevision>(`${path}/${encodeURIComponent(id)}/versions/${version}`, options)
