import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Button, Card, Input, PageHeader } from '../components/common';
import { authApi } from '../api/auth';
import { useUiLanguage } from '../contexts/UiLanguageContext';

type User = { id: string; email: string; role: string; isActive: boolean; emailVerified: boolean };
type Plan = { id: string; name: string; monthlyTokenLimit: number; maxConcurrentTasks: number; isActive: boolean };

export default function AdminUsersPage() {
  const { language } = useUiLanguage();
  const [users, setUsers] = useState<User[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [error, setError] = useState('');
  const [planForm, setPlanForm] = useState({ name: '', monthlyTokenLimit: '100000', maxConcurrentTasks: '1' });
  const [isSubmitting, setIsSubmitting] = useState(false);

  const load = useCallback(async () => {
    try {
      const [userResult, planResult] = await Promise.all([authApi.getAdminUsers(), authApi.getAdminPlans()]);
      setUsers(userResult.users);
      setPlans(planResult.plans);
      setError('');
    } catch {
      setError('Unable to load the administrator workspace.');
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const assign = async (userId: string, planId: string) => {
    try {
      await authApi.assignSubscription(userId, planId);
      await load();
      setError('');
    } catch {
      setError('Unable to assign the subscription.');
    }
  };

  const toggle = async (user: User) => {
    try {
      const updated = await authApi.setAdminUserActive(user.id, !user.isActive);
      setUsers((current) => current.map((item) => item.id === updated.id ? updated : item));
      setError('');
    } catch {
      setError('Unable to update this user.');
    }
  };

  const createPlan = async (event: FormEvent) => {
    event.preventDefault();
    setIsSubmitting(true);
    try {
      await authApi.createAdminPlan({
        name: planForm.name.trim(),
        monthlyTokenLimit: Number(planForm.monthlyTokenLimit),
        maxConcurrentTasks: Number(planForm.maxConcurrentTasks),
      });
      setPlanForm({ name: '', monthlyTokenLimit: '100000', maxConcurrentTasks: '1' });
      await load();
    } catch {
      setError('Unable to create this subscription plan. Plan names must be unique.');
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="page-shell space-y-6">
      <PageHeader title={language === 'en' ? 'User administration' : '用户管理'} description={language === 'en' ? 'Manage accounts and assign subscriptions.' : '管理账户并分配订阅方案。'} />
      {error ? <p role="alert" className="text-sm text-danger">{error}</p> : null}
      <Card className="p-4">
        <h2 className="text-base font-semibold">{language === 'en' ? 'Create subscription plan' : '创建订阅方案'}</h2>
        <form className="mt-4 grid gap-3 md:grid-cols-4" onSubmit={createPlan}>
          <Input
            aria-label={language === 'en' ? 'Plan name' : '方案名称'}
            placeholder={language === 'en' ? 'Plan name' : '方案名称'}
            value={planForm.name}
            onChange={(event) => setPlanForm({ ...planForm, name: event.target.value })}
          />
          <Input
            aria-label={language === 'en' ? 'Monthly token limit' : '月度 Token 限额'}
            type="number"
            min="1"
            value={planForm.monthlyTokenLimit}
            onChange={(event) => setPlanForm({ ...planForm, monthlyTokenLimit: event.target.value })}
          />
          <Input
            aria-label={language === 'en' ? 'Concurrent task limit' : '并发任务限制'}
            type="number"
            min="1"
            value={planForm.maxConcurrentTasks}
            onChange={(event) => setPlanForm({ ...planForm, maxConcurrentTasks: event.target.value })}
          />
          <Button type="submit" variant="settings-primary" size="lg" disabled={isSubmitting}>
            {language === 'en' ? 'Create plan' : '创建方案'}
          </Button>
        </form>
      </Card>
      <Card className="overflow-x-auto p-4">
        <table className="w-full min-w-[720px] text-left text-sm">
          <thead><tr className="border-b border-border text-muted-text"><th className="p-3">{language === 'en' ? 'Email' : '邮箱'}</th><th className="p-3">{language === 'en' ? 'Role' : '角色'}</th><th className="p-3">{language === 'en' ? 'Account' : '账户'}</th><th className="p-3">{language === 'en' ? 'Email verification' : '邮箱验证'}</th><th className="p-3">{language === 'en' ? 'Subscription' : '订阅'}</th><th className="p-3">{language === 'en' ? 'Action' : '操作'}</th></tr></thead>
          <tbody>{users.map((user) => (
            <tr key={user.id} className="border-b border-border/60">
              <td className="p-3">{user.email}</td><td className="p-3">{user.role}</td>
              <td className="p-3">{user.isActive ? (language === 'en' ? 'Active' : '启用') : (language === 'en' ? 'Disabled' : '停用')}</td>
              <td className="p-3">{user.emailVerified ? (language === 'en' ? 'Verified' : '已验证') : (language === 'en' ? 'Unverified' : '未验证')}</td>
              <td className="p-3"><select aria-label={`${language === 'en' ? 'Subscription for' : '订阅方案'} ${user.email}`} className="rounded-lg border border-border bg-base px-2 py-1" defaultValue="" onChange={(event) => { if (event.target.value) void assign(user.id, event.target.value); }}><option value="" disabled>{language === 'en' ? 'Assign plan' : '分配方案'}</option>{plans.filter((plan) => plan.isActive).map((plan) => <option key={plan.id} value={plan.id}>{plan.name}</option>)}</select></td>
              <td className="p-3"><button type="button" className="text-primary hover:underline" onClick={() => void toggle(user)}>{user.isActive ? (language === 'en' ? 'Disable' : '停用') : (language === 'en' ? 'Enable' : '启用')}</button></td>
            </tr>
          ))}</tbody>
        </table>
      </Card>
    </div>
  );
}
