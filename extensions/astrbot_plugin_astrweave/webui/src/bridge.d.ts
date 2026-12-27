export type Context = {
  target: string;
  locale: string;
  isDark: boolean;
  themeColors: Record<string, string>;
};

declare global {
  interface Window {
    AstrBotPluginView?: {
      ready(): Promise<Context>;
      onContext(handler: (context: Context) => void): () => void;
      apiGet<T>(endpoint: string, params?: Record<string, string>): Promise<T>;
      apiPost<T>(endpoint: string, body: unknown): Promise<T>;
    };
  }
}
