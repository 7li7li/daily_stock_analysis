import apiClient from './index';
import { toCamelCase } from './utils';
import type { TradingSignalResponse } from '../types/tradingSignals';

export const tradingSignalsApi = {
  async list(params: { stockCode?: string; watchlistStockCode?: string; signalPeriod?: 'daily' | 'intraday'; page?: number; pageSize?: number } = {}): Promise<TradingSignalResponse> {
    const response = await apiClient.get<Record<string, unknown>>('/api/v1/signals', {
      params: {
        ...(params.stockCode ? { stock_code: params.stockCode } : {}),
        ...(params.watchlistStockCode ? { watchlist_stock_code: params.watchlistStockCode } : {}),
        ...(params.signalPeriod ? { signal_period: params.signalPeriod } : {}),
        page: params.page ?? 1,
        page_size: params.pageSize ?? 50,
      },
    });
    return toCamelCase<TradingSignalResponse>(response.data);
  },
};
