import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import TradingSignalsPage from '../TradingSignalsPage';

const { list } = vi.hoisted(() => ({ list: vi.fn() }));

vi.mock('../../api/tradingSignals', () => ({
  tradingSignalsApi: { list },
}));

vi.mock('../../components/StockAutocomplete', () => ({
  StockAutocomplete: ({
    value,
    onChange,
    onSubmit,
    ariaLabel,
  }: {
    value: string;
    onChange: (value: string) => void;
    onSubmit: (code: string, name?: string, source?: 'manual' | 'autocomplete', metadata?: { displayCode?: string }) => void;
    ariaLabel?: string;
  }) => (
    <div>
      <input aria-label={ariaLabel} value={value} onChange={(event) => onChange(event.target.value)} />
      <button type="button" onClick={() => onSubmit('SH600519', '贵州茅台', 'autocomplete', { displayCode: '600519' })}>
        选择贵州茅台
      </button>
    </div>
  ),
}));

const response = {
  items: ['SH600519', 'SZ000001'],
  watchlist: ['SH600519', 'SZ000001'],
  targetCode: null,
  targetMode: 'watchlist' as const,
  watchlistVersion: 'version',
  monitorLimit: 10,
  enabled: true,
  stages: { SH600519: 'rising', SZ000001: 'entry_watch' },
  status: { daily: 'available', intraday: 'unavailable', intradayMessage: '行情不可用' },
  events: {
    items: [{
      id: -1,
      stockCode: 'SH600519',
      signalPeriod: 'daily' as const,
      signalType: '加仓观察',
      stage: 'rising',
      reason: '均线保持多头排列且收盘在 MA5 上方',
      metrics: {},
      dataSource: 'fixture',
      dataTimestamp: '2026-12-28T00:00:00',
      tradingDate: '2026-12-28',
      ruleVersion: 'v1',
    }],
    total: 1,
    page: 1,
    pageSize: 50,
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue(response);
});

describe('TradingSignalsPage', () => {
  it('lists the watchlist and loads an immediate query when a stock is selected', async () => {
    render(<MemoryRouter><TradingSignalsPage /></MemoryRouter>);

    expect(await screen.findByRole('button', { name: /SH600519/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /SZ000001/ })).toBeInTheDocument();
    expect(screen.getByLabelText('当前股票')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '查看信号规则' }));
    expect(screen.getByRole('dialog', { name: '信号规则' })).toBeInTheDocument();
    expect(screen.getByText(/放量跌破盘中均价/)).toBeInTheDocument();
    expect(screen.getByText(/大单与特大单净额分钟变化/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '关闭信号规则' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /SZ000001/ }));

    expect(await screen.findByText('加仓观察')).toBeInTheDocument();
    const latestSignalsHeading = screen.getByRole('heading', { name: '最新信号' });
    expect(latestSignalsHeading.parentElement).toHaveClass('px-5', 'pt-5');
    expect(list).toHaveBeenLastCalledWith({ stockCode: undefined, watchlistStockCode: 'SZ000001', signalPeriod: undefined });
  });

  it('queries a stock selected from the autocomplete suggestions', async () => {
    render(<MemoryRouter><TradingSignalsPage /></MemoryRouter>);

    await screen.findByRole('button', { name: /SH600519/ });
    fireEvent.click(screen.getByRole('button', { name: '选择贵州茅台' }));

    expect(await screen.findByText('加仓观察')).toBeInTheDocument();
    expect(screen.getByLabelText('当前股票')).toHaveValue('600519');
    expect(list).toHaveBeenLastCalledWith({ stockCode: 'SH600519', watchlistStockCode: undefined, signalPeriod: undefined });
  });
});
