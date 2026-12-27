import { ref } from 'vue';
import zh from './zh-CN.json';
import en from './en-US.json';

const messages = { 'zh-CN': zh, 'en-US': en };
export const locale = ref<keyof typeof messages>('zh-CN');

export function tm(key: string, params?: Record<string, string | number>) {
  let value: unknown = messages[locale.value];
  for (const part of key.split('.')) {
    if (!value || typeof value !== 'object') return key;
    value = (value as Record<string, unknown>)[part];
  }
  if (typeof value !== 'string') return key;
  return value.replace(/\{(\w+)\}/g, (_, name) => String(params?.[name] ?? ''));
}
