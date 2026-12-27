import { createApp } from 'vue';
import { createRouter, createMemoryHistory } from 'vue-router';
import { createVuetify } from 'vuetify';
import { aliases, mdi } from 'vuetify/iconsets/mdi-svg';
import 'vuetify/styles';
import App from './App.vue';
import AssistantPage from './assistant/AssistantPage.vue';
import { locale, tm } from './i18n';

async function start() {
  const bridge = window.AstrBotPluginView;
  if (!bridge || (await bridge.ready()).target !== 'plugin_page') throw new Error('Missing host');

  // Keep navigation inside the sandbox without using the host URL, cookies or storage.
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/assistant', component: AssistantPage }],
  });
  const field = { rounded: 'lg', variant: 'outlined', hideDetails: true };
  const choice = { color: 'primary', hideDetails: true };
  const vuetify = createVuetify({
    icons: { defaultSet: 'mdi', aliases, sets: { mdi } },
    defaults: {
      VTextField: field, VSelect: field, VCombobox: field,
      VSwitch: choice, VCheckbox: choice, VRadioGroup: choice,
      VBtn: { elevation: 0, rounded: 'pill' },
      VCard: { rounded: 'xl' },
    },
  });
  const off = bridge.onContext(context => {
    locale.value = context.locale.toLowerCase().startsWith('zh') ? 'zh-CN' : 'en-US';
    document.documentElement.lang = locale.value;
    document.title = tm('title');
    const mode = context.isDark ? 'dark' : 'light';
    const theme = vuetify.theme.themes.value[mode];
    if (theme) Object.assign(theme.colors, context.themeColors);
    vuetify.theme.global.name.value = mode;
  });
  window.addEventListener('pagehide', off, { once: true });
  await router.push('/assistant');
  createApp(App).use(vuetify).use(router).mount('#app');
}

start().catch(() => {
  const element = document.getElementById('app');
  if (element) element.textContent = navigator.language.startsWith('zh')
    ? '请从 AstrBot 的扩展功能中打开星织助手。'
    : 'Open AstrWeave Assistant from the AstrBot extensions sidebar.';
});
