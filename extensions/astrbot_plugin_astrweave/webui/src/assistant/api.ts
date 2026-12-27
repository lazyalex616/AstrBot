import { onBeforeUnmount } from 'vue';

export function onVisibility(handler: (visible: boolean) => void) {
  const change = () => handler(!document.hidden);
  document.addEventListener('visibilitychange', change);
  onBeforeUnmount(() => document.removeEventListener('visibilitychange', change));
}

export type Rule = {
  instructions: string;
  platform_id: string;
  session_id: string;
  enabled: boolean;
  mode: 'mention' | 'aware' | 'chat';
  keywords: string[];
  allow_users: string[];
  deny_users: string[];
  persona_id: string;
  provider_id: string;
  skills: string[];
  tools: string[];
  drawing: boolean;
  memory: boolean;
  quote: boolean;
  context_limit: number;
  timeout_seconds: number;
};

export type Job = {
  id: string;
  platform_id: string;
  session_id: string;
  state: 'skipped' | 'running' | 'cancelled' | 'completed' | 'failed' | 'uncertain';
  started_at: number;
};

export type Assistant = {
  revision: number;
  enabled: boolean;
  rules: Rule[];
  defaults: Omit<Rule, 'platform_id' | 'session_id' | 'provider_id'>;
  limits: {name: number; names: number; rules: number; instructions: number};
  platforms: string[];
  personas: string[];
  providers: string[];
  provider_details: {id: string; type: string; model: string; drawing: boolean}[];
  skills: string[];
  tools: string[];
  jobs: Job[];
};

export const channels = ['wechat', 'whatsapp', 'chatgpt', 'gemini'] as const;
export type Channel = typeof channels[number];
export type Pairing = {
  state: 'disabled' | 'connecting' | 'qr' | 'online' | 'offline' | 'error' | 'unavailable' | 'pending';
  qr?: string;
  url?: string;
  attempt?: string;
  reason?: string;
  expires_at?: number;
  stage?: 'risk' | 'login' | 'waiting' | 'checking' | 'select' | 'ready' | 'expired' | 'failed' | 'busy';
  owned?: boolean;
  risk_version?: number;
  terms_url?: string;
  acknowledged?: boolean;
  models?: {id: string; label: string; pro: boolean}[];
  model?: string;
  provider_id?: string;
  tools?: boolean;
  tools_available?: boolean;
  quota?: {state: string; remaining_percent?: number; reset_at?: string};
};
export type Connections = Partial<Record<Channel, Pairing>>;

export type RecentSession = {
  platform_id: string;
  session_id: string;
  private: boolean;
  received_at: number;
  name?: string;
  lease?: string;
};

export type Recent = {
  lease: string;
  code: string;
  expires_at: number;
  sessions: RecentSession[];
};

export function connectionLabel(kind: Channel, account?: Pairing) {
  if (!account) return 'state.unknown';
  if (kind === 'wechat' && account.reason === 'needs_review') return 'state.needs_review';
  if (account.reason === 'logged_out') return 'state.logged_out';
  if (account.state === 'unavailable') return 'state.unavailable';
  if (kind === 'gemini' && account.stage === 'login' && account.state !== 'pending') {
    return account.provider_id ? 'configured' : 'loginRequired';
  }
  if (kind === 'gemini' && account.stage) return 'googleStage.' + account.stage;
  if ((kind === 'chatgpt' || kind === 'gemini') && account.state === 'online') return 'configured';
  return 'state.' + account.state;
}

export type Trial = {
  text: string;
  sender_id: string;
  private: boolean;
  mentioned: boolean;
  quoted: boolean;
};

export type Preview = {
  direct: boolean;
  reason: 'stop' | 'disabled' | 'denied' | 'private' | 'mentioned' | 'quoted' | 'keyword' |
    'aware' | 'chat' | 'no_trigger';
};

// Bridge data crosses a structured-clone boundary. Strip Vue proxies before posting.
async function request<T>(path: string, body?: unknown): Promise<T> {
  const bridge = window.AstrBotPluginView!;
  return body === undefined ? bridge.apiGet<T>(path)
    : bridge.apiPost<T>(path, JSON.parse(JSON.stringify(body)));
}

export const assistantApi = {
  get: () => request<Assistant>('assistant'),
  save: ({ revision, enabled, rules }: Assistant) =>
    request<Assistant>('assistant', { revision, enabled, rules }),
  jobs: () => request<Pick<Assistant, 'jobs'>>('assistant/jobs'),
  clear: ({ platform_id, session_id }: Rule, revision: number) =>
    request('assistant/memory/clear', { platform_id, session_id, revision }),
  cancel: (id: string) => request('assistant/jobs/' + encodeURIComponent(id) + '/cancel', {}),
  async status(kind: Channel | 'summary' = 'summary') {
    const data = await window.AstrBotPluginView!.apiGet<Connections>('connect/status', { kind });
    for (const channel of channels) {
      const item = data[channel];
      if (channel !== kind && item) data[channel] = { state: item.state, stage: item.stage, reason: item.reason };
    }
    return data;
  },
  start: (kind: Channel, options?: { accepted: true; risk_version: number } | { relogin: true }) =>
    request<Pairing>('connect/start', { kind, ...options }),
  selectModel: (model: string, tools: boolean) =>
    request<Pairing>('connect/complete', { kind: 'gemini', model, tools }),
  recent: () => request<Recent>('assistant/recent'),
  match: () => request<Recent>('assistant/recent', {}),
  chats: () => request<Recent>('assistant/recent', { source: 'chats' }),
  complete: (kind: Channel, value: string, attempt?: string) =>
    request<Pairing>('connect/complete', { kind, value, attempt }),
  preview: (rule: Rule, trial: Trial) =>
    request<Preview>('assistant/preview', { rule, ...trial }),
  test: (rule: Rule, text: string, privateChat: boolean) =>
    request<{ text: string }>('assistant/test', { rule, text, private: privateChat }),
};
