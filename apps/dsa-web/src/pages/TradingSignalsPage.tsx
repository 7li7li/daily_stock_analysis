import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Activity, CircleHelp, RefreshCw, X, Radio } from 'lucide-react';
import { tradingSignalsApi } from '../api/tradingSignals';
import type { TradingSignalResponse } from '../types/tradingSignals';
import { StockAutocomplete } from '../components/StockAutocomplete';
import { AppPage, Badge, Card, EmptyState, InlineAlert, Loading, PageHeader, Select } from '../components/common';

const stageLabels: Record<string, string> = {
  risk: '风险', empty_watch: '空仓观察', acceleration: '加速', rising: '上升', entry_watch: '建仓观察', intraday: '盘中',
};

const SignalRulesDialog: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    closeButtonRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="trading-signal-rules-title"
        className="max-h-[90vh] w-full max-w-5xl overflow-y-auto rounded-2xl border border-border/70 bg-elevated p-5 shadow-2xl md:p-7"
        onClick={(event) => event.stopPropagation()}
      >
      <div className="mb-5 flex items-start justify-between gap-4">
        <div>
          <h2 id="trading-signal-rules-title" className="text-xl font-semibold text-foreground">信号规则</h2>
          <p className="mt-1 text-sm text-muted-text">规则版本 v4 · 只提供行情观察，不构成自动交易指令</p>
        </div>
        <button ref={closeButtonRef} type="button" className="btn-secondary shrink-0" onClick={onClose} aria-label="关闭信号规则">
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="grid gap-5 lg:grid-cols-2">
        <section aria-labelledby="daily-signal-rules">
          <h3 id="daily-signal-rules" className="mb-2 text-sm font-semibold text-foreground">日线阶段</h3>
          <ul className="space-y-1.5 text-sm leading-6 text-secondary-text">
            <li><strong className="text-foreground">风险</strong> 收盘低于前 10 日最低价，或从 MA20 上方下穿 MA20。</li>
            <li><strong className="text-foreground">空仓观察</strong> 收盘低于 MA20，但未触发风险条件。</li>
            <li><strong className="text-foreground">加速</strong> MA5 &gt; MA10 &gt; MA20，且近 5 日涨幅至少 8%。</li>
            <li><strong className="text-foreground">上升</strong> MA5 &gt; MA10 &gt; MA20。</li>
            <li><strong className="text-foreground">建仓观察</strong> 其他收盘站上 MA20 的情况。</li>
          </ul>
          <h3 className="mb-2 mt-4 text-sm font-semibold text-foreground">日线事件</h3>
          <ul className="space-y-1.5 text-sm leading-6 text-secondary-text">
            <li><strong className="text-foreground">建仓</strong> 收盘上穿 MA20，成交量达到前 20 日均量的 1.2 倍。</li>
            <li><strong className="text-foreground">启动 / 看多启动点</strong> 放量突破前 20 日高点，量比至少 1.2；达到 1.5 时增加看多启动点。</li>
            <li><strong className="text-foreground">金叉 / 趋势衰退</strong> MACD 快线分别上穿 / 下穿信号线。</li>
            <li><strong className="text-foreground">推进</strong> 上升或加速阶段突破前 10 日高点。</li>
            <li><strong className="text-foreground">加仓观察</strong> MA5 &gt; MA10 &gt; MA20 且收盘不低于 MA5。</li>
            <li><strong className="text-foreground">卖点 / 了结</strong> 收盘下穿 MA10 / MA20。</li>
            <li><strong className="text-foreground">短期支撑失守</strong> 收盘低于前 10 日最低价。</li>
            <li><strong className="text-foreground">高位异常波动</strong> 收盘高于 MA20 达 10%。</li>
            <li><strong className="text-foreground">异动预警（3日）</strong> 近 3 个已完成交易日累计上涨首次达到预警线，主板 16%、创业板和科创板 24%。</li>
            <li><strong className="text-foreground">异动预警（10日 / 30日）</strong> 近 10 日首次达到 80%，或近 30 日首次达到 160%。这是相对 100% / 200% 异动参考线提前 20% 的观察信号。</li>
            <li><strong className="text-foreground">异动下跌预警</strong> 3 日下跌达到主板 16%、创业板和科创板 24%；10 日下跌达到 40%；30 日下跌达到 56%。均在首次跨线时提醒。</li>
          </ul>
        </section>
        <section aria-labelledby="intraday-signal-rules">
          <h3 id="intraday-signal-rules" className="mb-2 text-sm font-semibold text-foreground">盘中信号</h3>
          <p className="mb-2 text-sm leading-6 text-secondary-text">使用已完成的 1 分钟 K。放量指当分钟成交量达到此前连续 5 根均量的 1.5 倍。盘中均价按当日成交额 ÷ 成交量计算。</p>
          <ul className="space-y-1.5 text-sm leading-6 text-secondary-text">
            <li><strong className="text-foreground">卖出观察</strong> 放量跌破盘中均价。</li>
            <li><strong className="text-foreground">强势确认</strong> 上分钟最低价触及均价上方 0.2% 范围且收盘守住，本分钟放量突破上分钟高点，并且可用时大单资金净额为正。</li>
            <li><strong className="text-foreground">冲高确认</strong> 放量收盘突破此前日内高点。</li>
            <li><strong className="text-foreground">买入观察</strong> 放量收复盘中均价。</li>
            <li><strong className="text-foreground">净额突增 / 突减</strong> 大单与特大单净额分钟变化达到成交额的 15%。</li>
            <li><strong className="text-foreground">日内高位预警</strong> 涨幅至少 3%，连续两根收盘都在各自日内高点的 0.2% 范围内。</li>
          </ul>
          <p className="mt-3 text-xs leading-5 text-muted-text">同一分钟的方向信号按卖出观察、强势确认、冲高确认、买入观察排序，最多记录一个。量化波动和高位预警可同时出现。净额信号依赖资金流，强势确认在资金流可用时要求净额为正。AkShare 备用源无资金流字段。</p>
          <p className="mt-2 text-xs leading-5 text-muted-text">以上是提前风险观察阈值。交易所监管判定使用相对对应基准指数的涨跌幅偏离值和具体交易所规则。日线用已完成日 K，盘中不在午休、休市、行情过期、分钟缺口或样本不足时推断信号。</p>
        </section>
      </div>
      </section>
    </div>
  );
};

const TradingSignalsPage: React.FC = () => {
  const [data, setData] = useState<TradingSignalResponse | null>(null);
  const [period, setPeriod] = useState<'all' | 'daily' | 'intraday'>('all');
  const [manualCode, setManualCode] = useState('');
  const [targetCode, setTargetCode] = useState<string | undefined>();
  const [selectedWatchlistCode, setSelectedWatchlistCode] = useState<string | undefined>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [rulesOpen, setRulesOpen] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await tradingSignalsApi.list({
        stockCode: targetCode,
        watchlistStockCode: selectedWatchlistCode,
        signalPeriod: period === 'all' ? undefined : period,
      }));
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : '交易信号加载失败');
    } finally {
      setLoading(false);
    }
  }, [period, selectedWatchlistCode, targetCode]);

  const handleManualStockSubmit = (
    code: string,
    _name?: string,
    _source?: 'manual' | 'autocomplete',
    metadata?: { displayCode?: string },
  ) => {
    if (!code.trim()) return;
    setManualCode(metadata?.displayCode ?? code);
    setTargetCode(code);
    setSelectedWatchlistCode(undefined);
  };

  useEffect(() => { void load(); }, [load]);

  return (
    <AppPage className="space-y-5">
      <PageHeader
        eyebrow="Signals"
        title="信号"
        description="独立于告警中心的日线趋势与盘中信号。支持自选股和手动输入沪深 A 股代码，不执行交易。"
        actions={(
          <>
            <button type="button" className="btn-secondary" onClick={() => setRulesOpen(true)} aria-label="查看信号规则" title="查看信号规则">
              <CircleHelp className="h-5 w-5" />
            </button>
            <button type="button" className="btn-secondary" onClick={() => void load()} disabled={loading}>
              <RefreshCw className="mr-2 h-4 w-4" />刷新
            </button>
          </>
        )}
      />
      {rulesOpen ? createPortal(<SignalRulesDialog onClose={() => setRulesOpen(false)} />, document.body) : null}

      {error ? <InlineAlert title="加载失败" message={error} variant="danger" /> : null}
      <Card title="信号范围" subtitle={data?.targetMode === 'manual' ? `手动查看 ${data.targetCode}` : data ? `当前自选 ${data.items.length} 只 · 盘中监控上限 ${data.monitorLimit} 只` : '正在读取自选股'} variant="bordered" padding="md">
        <div className="flex flex-wrap items-center gap-3">
          <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); handleManualStockSubmit(manualCode); }}>
            <div className="min-w-52">
              <span className="mb-1 block text-sm font-medium text-secondary-text">当前股票</span>
              <StockAutocomplete
                value={manualCode}
                onChange={setManualCode}
                onSubmit={handleManualStockSubmit}
                placeholder="输入股票代码或名称"
                ariaLabel="当前股票"
                className="h-10"
              />
            </div>
            <button type="submit" className="btn-secondary" disabled={loading}>查看</button>
            {targetCode || selectedWatchlistCode ? <button type="button" className="btn-secondary" onClick={() => { setManualCode(''); setTargetCode(undefined); setSelectedWatchlistCode(undefined); }}>显示全部自选股</button> : null}
          </form>
          <Select value={period} onChange={(value) => setPeriod(value as 'all' | 'daily' | 'intraday')} label="信号周期" options={[{ value: 'all', label: '全部周期' }, { value: 'daily', label: '日线趋势' }, { value: 'intraday', label: '盘中信号' }]} />
          <Badge variant={data?.enabled ? 'success' : 'default'}>{data?.enabled ? '后台监控已启用' : '后台监控未启用'}</Badge>
          {data && data.items.length > data.monitorLimit ? <Badge variant="warning">超出盘中监控额度的标的仍可查看日线</Badge> : null}
        </div>
        {data ? <p className="mt-3 text-xs text-muted-text">日线数据：{data.status.daily === 'available' ? '可用' : '不可用'} · 盘中数据：{data.status.intraday === 'available' ? data.status.intradayMessage ?? '可用' : data.status.intradayMessage ?? '不可用'} · 沪深 300：{data.status.indexMessage ?? '不可用'} · 板块：{data.status.boardMessage ?? '不可用'}</p> : null}
      </Card>

      {data && data.items.length > 0 ? (
        <Card title={data.targetMode === 'manual' ? '当前标的' : '自选股'} subtitle={data.targetMode === 'manual' ? '手动标的当前阶段' : '点击股票查看即时信号'} variant="bordered" padding="md">
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {data.watchlist.map((code) => (
              <button
                key={code}
                type="button"
                className="rounded-xl border border-border/60 bg-elevated/30 px-4 py-3 text-left transition hover:border-primary/50 hover:bg-elevated/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
                aria-pressed={selectedWatchlistCode === code || targetCode === code}
                onClick={() => {
                  setManualCode('');
                  setTargetCode(undefined);
                  setSelectedWatchlistCode((current) => current === code ? undefined : code);
                }}
              >
                <div className="text-sm font-semibold">{code}</div>
                <div className="mt-1 text-sm text-secondary-text">{stageLabels[data.stages[code]] ?? data.stages[code] ?? '点击查询'}</div>
              </button>
            ))}
          </div>
        </Card>
      ) : null}

      {loading ? <Loading label="正在加载信号" /> : null}
      {!loading && data?.events.items.length === 0 ? <EmptyState icon={<Activity className="h-6 w-6" />} title="暂无信号事件" description="后台监控启用后，完成的日线或分钟行情满足规则时会记录信号。" /> : null}
      {!loading && data && data.events.items.length > 0 ? (
        <Card variant="bordered" padding="none">
          <div className="flex items-center justify-between gap-3 px-5 pb-3 pt-5">
            <h2 className="text-lg font-semibold text-foreground">最新信号</h2>
            <p className="text-xs text-muted-text">{data.targetCode ? `${data.targetCode} · ` : ''}共 {data.events.total} 条记录</p>
          </div>
          <div className="divide-y divide-border/50">
            {data.events.items.map((event) => (
              <div key={event.id} className="grid gap-3 px-5 py-4 md:grid-cols-[150px_minmax(0,1fr)_180px] md:items-start">
                <div>
                  <div className="flex items-center gap-2 font-semibold"><Radio className="h-4 w-4 text-primary" />{event.stockCode}</div>
                  <div className="mt-1 text-xs text-muted-text">{event.tradingDate ?? event.dataTimestamp ?? '--'}</div>
                </div>
                <div>
                  <div className="flex flex-wrap items-center gap-2"><Badge variant={event.signalPeriod === 'daily' ? 'info' : 'warning'}>{event.signalPeriod === 'daily' ? '日线趋势' : '盘中信号'}</Badge><span className="font-medium">{event.signalType}</span><span className="text-sm text-secondary-text">{stageLabels[event.stage] ?? event.stage}</span></div>
                  <p className="mt-2 text-sm text-secondary-text">{event.reason}</p>
                </div>
                <div className="text-xs text-muted-text">来源：{event.dataSource ?? '未知'}<br />数据时间：{event.dataTimestamp ?? '--'}<br />规则：{event.ruleVersion}</div>
              </div>
            ))}
          </div>
        </Card>
      ) : null}
    </AppPage>
  );
};

export default TradingSignalsPage;
