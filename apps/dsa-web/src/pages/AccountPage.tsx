import { useEffect, useState } from 'react';
import { Card, PageHeader } from '../components/common';
import { authApi, type AuthStatusResponse } from '../api/auth';
import { useAuth } from '../contexts/AuthContext';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import SaasNotificationConfigCard from '../components/settings/SaasNotificationConfigCard';

export default function AccountPage() {
  const { user, saasMode } = useAuth();
  const { language } = useUiLanguage();
  const [usage, setUsage] = useState<Awaited<ReturnType<typeof authApi.getUsage>> | null>(null);
  const [subscription, setSubscription] = useState<AuthStatusResponse['subscription']>(null);

  useEffect(() => {
    let active = true;
    void Promise.all([authApi.getUsage(), authApi.getStatus()]).then(([usageResult, status]) => {
      if (!active) return;
      setUsage(usageResult);
      setSubscription(status.subscription ?? null);
    }).catch(() => {
      if (active) setSubscription(null);
    });
    return () => { active = false; };
  }, []);

  return (
    <div className="page-shell space-y-6">
      <PageHeader title={language === 'en' ? 'Account' : '账户'} description={user?.email ?? ''} />
      <div className="grid gap-4 md:grid-cols-2">
        {!usage?.unlimited && <Card className="p-5">
          <h2 className="text-base font-semibold">{language === 'en' ? 'Subscription' : '订阅'}</h2>
          <p className="mt-3 text-sm text-secondary-text">{language === 'en' ? 'Plan' : '方案'} {subscription?.plan ?? (language === 'en' ? 'Unavailable' : '不可用')}</p>
          <p className="mt-1 text-sm text-secondary-text">{language === 'en' ? 'Status' : '状态'} {subscription?.isActive ? (language === 'en' ? 'Active' : '有效') : subscription?.status ?? (language === 'en' ? 'Inactive' : '未启用')}</p>
          <p className="mt-1 text-sm text-secondary-text">{language === 'en' ? 'Concurrent analysis tasks' : '并发分析任务'} {subscription?.maxConcurrentTasks ?? 0}</p>
          <p className="mt-1 text-sm text-secondary-text">{language === 'en' ? 'Period ends' : '周期结束'} {subscription?.periodEnd ? new Date(subscription.periodEnd).toLocaleDateString(language === 'en' ? 'en-US' : 'zh-CN') : '—'}</p>
        </Card>}
        <Card className={usage?.unlimited ? 'p-5 md:col-span-2' : 'p-5'}>
          <h2 className="text-base font-semibold">{language === 'en' ? 'Model usage' : '模型用量'}</h2>
          <p className="mt-3 text-sm text-secondary-text">{language === 'en' ? 'Used' : '已用'} {usage?.usedTokens.toLocaleString() ?? '—'} tokens</p>
          {usage?.unlimited ? (
            <p className="mt-1 text-sm text-secondary-text">{language === 'en' ? 'Administrator · Unlimited usage' : '管理员 · 用量不限'}</p>
          ) : (
            <>
              <p className="mt-1 text-sm text-secondary-text">{language === 'en' ? 'Reserved' : '预留'} {usage?.reservedTokens.toLocaleString() ?? '—'} tokens</p>
              <p className="mt-1 text-sm text-secondary-text">{language === 'en' ? 'Remaining' : '剩余'} {usage?.remainingTokens.toLocaleString() ?? '—'} / {usage?.monthlyTokenLimit.toLocaleString() ?? '—'} tokens</p>
            </>
          )}
        </Card>
      </div>
      {saasMode ? <SaasNotificationConfigCard /> : null}
    </div>
  );
}
