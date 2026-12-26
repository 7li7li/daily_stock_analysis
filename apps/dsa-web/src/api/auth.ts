import apiClient from './index';

export type AuthStatusResponse = {
  authEnabled: boolean;
  loggedIn: boolean;
  passwordSet?: boolean;
  passwordChangeable?: boolean;
  setupState: 'enabled' | 'password_retained' | 'no_password';
  saasMode?: boolean;
  user?: { id: string; email: string; role: 'admin' | 'user' };
  subscription?: { status: string; plan: string; monthlyTokenLimit: number; maxConcurrentTasks: number; periodEnd: string; isActive: boolean } | null;
};

export const authApi = {
  async getStatus(): Promise<AuthStatusResponse> {
    const { data } = await apiClient.get<AuthStatusResponse>('/api/v1/auth/status');
    return data;
  },

  async updateSettings(
    authEnabled: boolean,
    password?: string,
    passwordConfirm?: string,
    currentPassword?: string
  ): Promise<AuthStatusResponse> {
    const body: {
      authEnabled: boolean;
      password?: string;
      passwordConfirm?: string;
      currentPassword?: string;
    } = { authEnabled };
    if (password !== undefined) {
      body.password = password;
    }
    if (passwordConfirm !== undefined) {
      body.passwordConfirm = passwordConfirm;
    }
    if (currentPassword !== undefined) {
      body.currentPassword = currentPassword;
    }
    const { data } = await apiClient.post<AuthStatusResponse>('/api/v1/auth/settings', body);
    return data;
  },

  async login(password: string, passwordConfirm?: string, email?: string): Promise<void> {
    const body: { password: string; passwordConfirm?: string; email?: string } = { password };
    if (email !== undefined) body.email = email;
    if (passwordConfirm !== undefined) {
      body.passwordConfirm = passwordConfirm;
    }
    await apiClient.post('/api/v1/auth/login', body);
  },

  async changePassword(
    currentPassword: string,
    newPassword: string,
    newPasswordConfirm: string
  ): Promise<void> {
    await apiClient.post('/api/v1/auth/change-password', {
      currentPassword,
      newPassword,
      newPasswordConfirm,
    });
  },

  async logout(): Promise<void> {
    await apiClient.post('/api/v1/auth/logout');
  },

  async register(email: string, password: string): Promise<void> {
    await apiClient.post('/api/v1/auth/register', { email, password });
  },

  async verifyEmail(token: string): Promise<void> {
    await apiClient.post('/api/v1/auth/verify-email', { token });
  },

  async requestPasswordReset(email: string): Promise<void> {
    await apiClient.post('/api/v1/auth/password/forgot', { email });
  },

  async resetPassword(token: string, password: string): Promise<void> {
    await apiClient.post('/api/v1/auth/password/reset', { token, password });
  },

  async getAccount() {
    const { data } = await apiClient.get('/api/v1/auth/account');
    return data as { id: string; email: string; role: 'admin' | 'user'; emailVerified: boolean };
  },

  async getNotificationConfig() {
    const { data } = await apiClient.get('/api/v1/auth/notification-config');
    return data as { values: Record<string, string> };
  },

  async updateNotificationConfig(values: Record<string, string>) {
    const { data } = await apiClient.patch('/api/v1/auth/notification-config', { values });
    return data as { values: Record<string, string> };
  },

  async getUsage() {
    const { data } = await apiClient.get('/api/v1/auth/account/usage');
    return data as { usedTokens: number; reservedTokens: number; remainingTokens: number; monthlyTokenLimit: number; unlimited?: boolean };
  },

  async getAdminUsers(search?: string) {
    const { data } = await apiClient.get('/api/v1/auth/admin/users', { params: { search } });
    return data as { users: Array<{ id: string; email: string; role: string; isActive: boolean; emailVerified: boolean }> };
  },

  async setAdminUserActive(userId: string, active: boolean) {
    const { data } = await apiClient.patch(`/api/v1/auth/admin/users/${userId}`, null, { params: { active } });
    return data as { id: string; email: string; role: string; isActive: boolean; emailVerified: boolean };
  },

  async getAdminPlans() {
    const { data } = await apiClient.get('/api/v1/auth/admin/plans');
    return data as { plans: Array<{ id: string; name: string; monthlyTokenLimit: number; maxConcurrentTasks: number; isActive: boolean }> };
  },

  async createAdminPlan(input: { name: string; monthlyTokenLimit: number; maxConcurrentTasks: number }) {
    const { data } = await apiClient.post('/api/v1/auth/admin/plans', input);
    return data as { id: string; name: string; monthlyTokenLimit: number; maxConcurrentTasks: number; isActive: boolean };
  },

  async assignSubscription(userId: string, planId: string, days = 31) {
    const { data } = await apiClient.post(`/api/v1/auth/admin/users/${userId}/subscription`, { planId, days });
    return data as { id: string; userId: string; planId: string; status: string; periodEnd: string };
  },
};
