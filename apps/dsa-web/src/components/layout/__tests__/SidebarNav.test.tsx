import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SidebarNav } from '../SidebarNav';

const completionBadgeState = { value: true };
const authState = { saasMode: false, role: null as 'admin' | 'user' | null };

vi.mock('../../../stores/agentChatStore', () => ({
  useAgentChatStore: (selector: (state: { completionBadge: boolean }) => unknown) =>
    selector({ completionBadge: completionBadgeState.value }),
}));

vi.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ saasMode: authState.saasMode, user: authState.role ? { role: authState.role } : null }),
}));

describe('SidebarNav', () => {
  beforeEach(() => {
    authState.saasMode = false;
    authState.role = null;
  });

  it('hides administrator routes from SaaS users', () => {
    authState.saasMode = true;
    authState.role = 'user';

    render(<MemoryRouter initialEntries={['/']}><SidebarNav /></MemoryRouter>);

    expect(screen.queryByRole('link', { name: '设置' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: '数据中心' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: '用量' })).toHaveAttribute('href', '/usage');
    expect(screen.getByRole('link', { name: '账户' })).toHaveAttribute('href', '/account');

    authState.saasMode = false;
    authState.role = null;
  });

  it('keeps administrator routes visible to SaaS administrators', () => {
    authState.saasMode = true;
    authState.role = 'admin';

    render(<MemoryRouter initialEntries={['/']}><SidebarNav /></MemoryRouter>);

    expect(screen.getByRole('link', { name: '设置' })).toHaveAttribute('href', '/settings');
    expect(screen.getByRole('link', { name: '数据中心' })).toHaveAttribute('href', '/data');
    expect(screen.getByRole('link', { name: '账户' })).toHaveAttribute('href', '/account');
    expect(screen.getByRole('link', { name: '用户管理' })).toHaveAttribute('href', '/admin/users');

    authState.saasMode = false;
    authState.role = null;
  });

  it('keeps screening directly after chat without requiring configuration', () => {
    render(<MemoryRouter initialEntries={['/']}><SidebarNav /></MemoryRouter>);

    expect(screen.getByRole('link', { name: '选股' })).toHaveAttribute('href', '/screening');
    const hrefs = screen.getAllByRole('link').map((link) => link.getAttribute('href'));
    expect(hrefs.slice(0, 5)).toEqual(['/', '/chat', '/screening', '/portfolio', '/decision-signals']);
    expect(screen.getByText('投研分析')).toBeInTheDocument();
    expect(screen.getByText('组合与验证')).toBeInTheDocument();
    expect(screen.getByText('系统')).toBeInTheDocument();
  });

  it('shows the shared completion badge only when chat completion is pending', () => {
    completionBadgeState.value = true;

    const { rerender } = render(
      <MemoryRouter initialEntries={['/chat']}>
        <SidebarNav />
      </MemoryRouter>,
    );

    expect(screen.getByTestId('chat-completion-badge')).toBeInTheDocument();
    expect(screen.getByLabelText('问股有新消息')).toBeInTheDocument();

    completionBadgeState.value = false;
    rerender(
      <MemoryRouter initialEntries={['/chat']}>
        <SidebarNav />
      </MemoryRouter>,
    );

    expect(screen.queryByTestId('chat-completion-badge')).not.toBeInTheDocument();
  });

  it('renders the alerts navigation item and marks it active', () => {
    render(
      <MemoryRouter initialEntries={['/alerts']}>
        <SidebarNav />
      </MemoryRouter>,
    );

    const alertsLink = screen.getByRole('link', { name: '告警' });
    expect(alertsLink).toHaveAttribute('href', '/alerts');
    expect(alertsLink).toHaveClass('font-medium');
  });

  it('places trading signals between backtest and alerts', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <SidebarNav />
      </MemoryRouter>,
    );

    const researchLinks = screen.getAllByRole('link');
    const backtestIndex = researchLinks.findIndex((link) => link.getAttribute('href') === '/backtest');
    const tradingSignalsIndex = researchLinks.findIndex((link) => link.getAttribute('href') === '/trading-signals');
    const alertsIndex = researchLinks.findIndex((link) => link.getAttribute('href') === '/alerts');

    expect(backtestIndex).toBeGreaterThanOrEqual(0);
    expect(backtestIndex).toBeLessThan(tradingSignalsIndex);
    expect(tradingSignalsIndex).toBeLessThan(alertsIndex);
  });

  it('renders the AI signals navigation item and marks it active', () => {
    render(
      <MemoryRouter initialEntries={['/decision-signals']}>
        <SidebarNav />
      </MemoryRouter>,
    );

    const signalsLink = screen.getByRole('link', { name: 'AI 建议' });
    expect(signalsLink).toHaveAttribute('href', '/decision-signals');
    expect(signalsLink).toHaveClass('font-medium');
  });

  it('renders the data center navigation item and marks it active', () => {
    render(
      <MemoryRouter initialEntries={['/data']}>
        <SidebarNav />
      </MemoryRouter>,
    );

    const link = screen.getByRole('link', { name: '数据中心' });
    expect(link).toHaveAttribute('href', '/data');
    expect(link).toHaveClass('font-medium');
  });

  it('keeps the navigation focused on app routes without account or utility controls', () => {
    render(<MemoryRouter><SidebarNav variant="rail" /></MemoryRouter>);

    const nav = screen.getByRole('navigation', { name: '主导航' });
    expect(nav).toHaveClass('min-h-0', 'overflow-y-auto');
    expect(screen.queryByRole('button', { name: '退出' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '切换主题' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: '账户' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: '设置' })).toHaveClass('shrink-0');
  });

});
