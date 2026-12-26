import { useEffect, useState } from 'react';
import { Button, Card, Input } from '../common';
import { authApi } from '../../api/auth';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

const FIELDS = [
  ['TELEGRAM_BOT_TOKEN', 'Telegram Bot Token'], ['TELEGRAM_CHAT_ID', 'Telegram Chat ID'],
  ['TELEGRAM_MESSAGE_THREAD_ID', 'Telegram topic ID'],
  ['FEISHU_WEBHOOK_URL', 'Feishu Webhook URL'], ['FEISHU_APP_ID', 'Feishu App ID'], ['FEISHU_APP_SECRET', 'Feishu App Secret'], ['FEISHU_CHAT_ID', 'Feishu Chat ID'],
  ['FEISHU_RECEIVE_ID_TYPE', 'Feishu receive ID type'], ['FEISHU_DOMAIN', 'Feishu domain'],
  ['DINGTALK_WEBHOOK_URL', 'DingTalk Webhook URL'], ['DINGTALK_SECRET', 'DingTalk secret'],
  ['WECHAT_WEBHOOK_URL', 'WeCom Webhook URL'], ['EMAIL_SENDER', 'Email sender'],
  ['EMAIL_PASSWORD', 'Email password'], ['EMAIL_RECEIVERS', 'Email receivers'], ['EMAIL_SENDER_NAME', 'Email sender name'],
  ['PUSHOVER_USER_KEY', 'Pushover user key'], ['PUSHOVER_API_TOKEN', 'Pushover API token'],
  ['PUSHPLUS_TOKEN', 'PushPlus token'], ['NTFY_URL', 'ntfy URL'], ['NTFY_TOKEN', 'ntfy token'],
  ['PUSHPLUS_TOPIC', 'PushPlus topic'], ['GOTIFY_URL', 'Gotify URL'], ['GOTIFY_TOKEN', 'Gotify token'],
  ['SERVERCHAN3_SENDKEY', 'ServerChan send key'], ['CUSTOM_WEBHOOK_URLS', 'Custom webhook URLs'],
  ['CUSTOM_WEBHOOK_BEARER_TOKEN', 'Custom webhook bearer token'], ['DISCORD_WEBHOOK_URL', 'Discord Webhook URL'],
  ['DISCORD_BOT_TOKEN', 'Discord Bot Token'], ['DISCORD_MAIN_CHANNEL_ID', 'Discord channel ID'],
  ['SLACK_WEBHOOK_URL', 'Slack Webhook URL'], ['SLACK_BOT_TOKEN', 'Slack Bot Token'], ['SLACK_CHANNEL_ID', 'Slack channel ID'],
  ['ASTRBOT_URL', 'AstrBot URL'], ['ASTRBOT_TOKEN', 'AstrBot token'],
  ['WECOM_AIBOT_ENABLED', 'WeCom AI Bot enabled'], ['WECOM_AIBOT_BOT_ID', 'WeCom AI Bot ID'], ['WECOM_AIBOT_SECRET', 'WeCom AI Bot secret'],
  ['WECOM_AIBOT_PUSH_ENABLED', 'WeCom AI Bot push enabled'], ['WECOM_AIBOT_PUSH_CHAT_ID', 'WeCom AI Bot chat ID'],
] as const;

export default function SaasNotificationConfigCard() {
  const { language } = useUiLanguage();
  const [values, setValues] = useState<Record<string, string>>({});
  const [status, setStatus] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    void authApi.getNotificationConfig().then((result) => { if (active) setValues(result.values); }).catch(() => { if (active) setStatus(language === 'en' ? 'Unable to load notification settings.' : '无法加载通知设置。'); });
    return () => { active = false; };
  }, [language]);

  const save = async () => {
    setSaving(true);
    try {
      const result = await authApi.updateNotificationConfig(values);
      setValues(result.values);
      setStatus(language === 'en' ? 'Saved.' : '已保存。');
    } catch { setStatus(language === 'en' ? 'Unable to save notification settings.' : '通知设置保存失败。'); }
    finally { setSaving(false); }
  };

  return (
    <Card className="p-5">
      <h2 className="text-base font-semibold">{language === 'en' ? 'My notification channels' : '我的通知渠道'}</h2>
      <p className="mt-1 text-sm text-secondary-text">{language === 'en' ? 'These channels belong to your account.' : '这些渠道仅属于当前账户。'}</p>
      <div className="mt-4 grid gap-3 md:grid-cols-2">
        {FIELDS.map(([key, label]) => (
          <Input
            key={key}
            label={label}
            type={/TOKEN|PASSWORD|SECRET|KEY/.test(key) ? 'password' : 'text'}
            value={values[key] === '******' ? '' : values[key] ?? ''}
            placeholder={values[key] === '******' ? '******' : ''}
            onChange={(event) => setValues((current) => ({ ...current, [key]: event.target.value }))}
          />
        ))}
      </div>
      <div className="mt-4 flex items-center gap-3">
        <Button variant="settings-primary" disabled={saving} onClick={() => void save()}>
          {language === 'en' ? 'Save channels' : '保存渠道'}
        </Button>
        {status ? <span className="text-sm text-secondary-text">{status}</span> : null}
      </div>
    </Card>
  );
}
