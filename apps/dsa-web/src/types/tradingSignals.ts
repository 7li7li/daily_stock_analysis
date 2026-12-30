export type TradingSignalEvent = {
  id: number;
  stockCode: string;
  signalPeriod: 'daily' | 'intraday';
  signalType: string;
  stage: string;
  reason: string;
  metrics: Record<string, unknown>;
  dataSource?: string | null;
  dataTimestamp?: string | null;
  tradingDate?: string | null;
  ruleVersion: string;
};

export type TradingSignalResponse = {
  items: string[];
  watchlist: string[];
  targetCode?: string | null;
  targetMode: 'watchlist' | 'manual';
  watchlistVersion: string;
  monitorLimit: number;
  enabled: boolean;
  stages: Record<string, string>;
  status: Record<string, string> & { intradayMessage?: string; indexMessage?: string; boardMessage?: string };
  events: {
    items: TradingSignalEvent[];
    total: number;
    page: number;
    pageSize: number;
  };
};
