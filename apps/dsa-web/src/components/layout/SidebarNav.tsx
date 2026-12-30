import React from 'react';
import { Activity, BarChart3, Bell, BriefcaseBusiness, Database, Gauge, Home, MessageSquareQuote, Radio, Search, Settings2, UserRound, UsersRound } from 'lucide-react';
import { NavLink } from 'react-router-dom';
import { useAgentChatStore } from '../../stores/agentChatStore';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { useAuth } from '../../contexts/AuthContext';
import type { UiTextKey } from '../../i18n/uiText';
import { cn } from '../../utils/cn';
import { StatusDot } from '../common/StatusDot';

type SidebarNavProps = {
  collapsed?: boolean;
  onNavigate?: () => void;
  variant?: 'default' | 'rail';
};

type NavItem = {
  key: string;
  labelKey: UiTextKey;
  to: string;
  icon: React.ComponentType<{ className?: string }>;
  exact?: boolean;
  badge?: 'completion';
};

type NavGroup = {
  key: 'research' | 'portfolio' | 'system' | 'account';
  labelKey: UiTextKey;
  items: NavItem[];
};

const NAV_GROUPS: NavGroup[] = [
  {
    key: 'research',
    labelKey: 'layout.navGroup.research',
    items: [
      { key: 'home', labelKey: 'layout.nav.home', to: '/', icon: Home, exact: true },
      { key: 'chat', labelKey: 'layout.nav.chat', to: '/chat', icon: MessageSquareQuote, badge: 'completion' },
      { key: 'screening', labelKey: 'layout.nav.screening', to: '/screening', icon: Search },
    ],
  },
  {
    key: 'portfolio',
    labelKey: 'layout.navGroup.portfolio',
    items: [
      { key: 'portfolio', labelKey: 'layout.nav.portfolio', to: '/portfolio', icon: BriefcaseBusiness },
      { key: 'decision-signals', labelKey: 'layout.nav.decisionSignals', to: '/decision-signals', icon: Activity },
      { key: 'backtest', labelKey: 'layout.nav.backtest', to: '/backtest', icon: BarChart3 },
      { key: 'trading-signals', labelKey: 'layout.nav.tradingSignals', to: '/trading-signals', icon: Radio },
      { key: 'alerts', labelKey: 'layout.nav.alerts', to: '/alerts', icon: Bell },
    ],
  },
  {
    key: 'system',
    labelKey: 'layout.navGroup.system',
    items: [
      { key: 'data', labelKey: 'layout.nav.dataCenter', to: '/data', icon: Database },
      { key: 'usage', labelKey: 'layout.nav.usage', to: '/usage', icon: Gauge },
      { key: 'settings', labelKey: 'layout.nav.settings', to: '/settings', icon: Settings2 },
    ],
  },
];

export const SidebarNav: React.FC<SidebarNavProps> = ({ collapsed = false, onNavigate, variant = 'default' }) => {
  const { t } = useUiLanguage();
  const { saasMode, user } = useAuth();
  const completionBadge = useAgentChatStore((state) => state.completionBadge);
  const isSaasUser = saasMode && user?.role !== 'admin';
  const navGroups: NavGroup[] = saasMode
    ? [
        ...NAV_GROUPS.map((group) => ({
        ...group,
        items: isSaasUser
          ? group.items.filter((item) => item.key !== 'data' && item.key !== 'settings')
          : group.items,
      })),
        {
          key: 'account' as const,
          labelKey: 'layout.navGroup.account',
          items: [
            { key: 'account', labelKey: 'layout.nav.account', to: '/account', icon: UserRound },
            ...(user?.role === 'admin'
              ? [{ key: 'admin-users', labelKey: 'layout.nav.adminUsers' as const, to: '/admin/users', icon: UsersRound }]
              : []),
          ],
        },
      ]
    : NAV_GROUPS;
  const isRail = variant === 'rail';
  const itemBaseClass = cn(
    'group relative flex h-[var(--nav-item-height)] w-full items-center overflow-hidden rounded-2xl border border-transparent text-sm leading-none text-secondary-text transition-all',
    isRail
      ? 'justify-center gap-2.5 px-2'
      : collapsed
        ? 'justify-center px-0'
        : 'gap-3 px-[var(--nav-item-padding-x)]'
  );
  const itemInteractiveClass = cn(
    itemBaseClass,
    'hover:bg-[var(--nav-hover-bg)] hover:text-foreground'
  );
  const itemActiveClass = 'border-[var(--nav-active-border)] bg-[var(--nav-active-bg)] font-medium text-[hsl(var(--primary))]';
  const itemIconClass = cn(isRail ? 'h-[18px] w-[18px]' : 'h-5 w-5', 'shrink-0');
  const itemLabelClass = cn('truncate', isRail ? 'text-center' : '');

  return (
    <div className={cn('flex min-h-0 w-full flex-col', isRail ? '' : 'h-full')}>
      <div
        className={cn(
          'flex shrink-0 items-center',
          isRail ? 'mb-5 justify-center gap-2 pt-1' : 'mb-4 gap-2 px-1',
          collapsed || isRail ? 'justify-center' : ''
        )}
      >
        <div
          className={cn(
            'flex items-center justify-center bg-primary-gradient text-[hsl(var(--primary-foreground))] shadow-[0_12px_28px_var(--nav-brand-shadow)]',
            isRail ? 'h-9 w-9 rounded-[1rem]' : 'h-10 w-10 rounded-2xl'
          )}
        >
          <BarChart3 className={cn(isRail ? 'h-[19px] w-[19px]' : 'h-5 w-5')} />
        </div>
        {!collapsed ? (
          <p className={cn('min-w-0 truncate font-semibold text-foreground', isRail ? 'text-[0.95rem] leading-none' : 'text-sm')}>DSA</p>
        ) : null}
      </div>

      <nav className={cn('flex flex-col gap-1.5', isRail ? 'min-h-0 overflow-y-auto' : 'flex-1')} aria-label={t('layout.mainNav')}>
        {navGroups.map((group, groupIndex) => (
          <React.Fragment key={group.key}>
            {!collapsed && !isRail ? (
              <p
                className={cn(
                  'select-none px-3 pb-0.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-muted-text/75',
                  groupIndex > 0 ? 'pt-2.5' : 'pt-0.5',
                )}
              >
                {t(group.labelKey)}
              </p>
            ) : groupIndex > 0 ? (
              <div className="my-1 border-t border-border/40" aria-hidden="true" />
            ) : null}
            {group.items.map(({ key, labelKey, to, icon: Icon, exact, badge }) => {
              const label = t(labelKey);
              return (
                <NavLink
                  key={key}
                  to={to}
                  end={exact}
                  onClick={onNavigate}
                  aria-label={label}
                  className={({ isActive }) =>
                    cn(
                      itemInteractiveClass,
                      'shrink-0',
                      isActive ? itemActiveClass : ''
                    )
                  }
                >
                  {({ isActive }) => (
                    <>
                      <Icon className={cn(itemIconClass, isActive ? 'text-[var(--nav-icon-active)]' : 'text-current')} />
                      {!collapsed ? <span className={itemLabelClass}>{label}</span> : null}
                      {badge === 'completion' && completionBadge ? (
                        <StatusDot
                          tone="info"
                          data-testid="chat-completion-badge"
                          className={cn(
                            'absolute right-3 border-2 border-background shadow-[0_0_10px_var(--nav-indicator-shadow)]',
                            collapsed ? 'right-2 top-2' : ''
                          )}
                          aria-label={t('layout.newChatMessage')}
                        />
                      ) : null}
                    </>
                  )}
                </NavLink>
              );
            })}
          </React.Fragment>
        ))}

      </nav>

    </div>
  );
};
