import type { components } from '../../../generated/api-schema'

export type PortfolioCloseRequest = components['schemas']['PortfolioCloseRequest']
export type PortfolioCloseResponse = components['schemas']['PortfolioCloseResponse']
export type PortfolioCloseView = PortfolioCloseResponse['view']
export type PortfolioCloseCurrency = PortfolioCloseResponse['base_currency']
