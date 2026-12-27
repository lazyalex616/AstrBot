<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { Copy, RefreshCw } from '@lucide/vue';
import { tm } from '../i18n';
import { assistantApi, channels, type Connections, type Pairing } from './api';
import ChannelIcon from './ChannelIcon.vue';

const route = useRoute();
const kind = computed(() => channels.find(it => it === route.query.kind) ?? 'wechat');
const subscription = computed(() => ['chatgpt','gemini'].includes(kind.value));
const accounts = ref<Connections>({});
const current = computed(() => accounts.value[kind.value]);
const auth = ref<Pairing>();
const qr = computed(() => {
  const source = current.value?.qr;
  return source?.startsWith('data:image/png;base64,') ? source : '';
});
const authUrl = computed(() => {
  if (!auth.value?.url) return '';
  try {
    const url = new URL(auth.value.url);
    return url.protocol === 'https:' ? url.href : '';
  } catch {
    return '';
  }
});
const value = ref('');
const linkField = ref<HTMLInputElement>();
const copyResult = ref('');

async function copyLink() {
  if (!authUrl.value) return;
  // The plugin sandbox may deny clipboard permission. Keep the URL selectable.
  linkField.value?.select();
  const selected = kind.value;
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(authUrl.value);
    else if (!document.execCommand('copy')) throw new Error('Clipboard unavailable');
    if (selected === kind.value) copyResult.value = tm('copied');
  } catch {
    if (selected !== kind.value) return;
    linkField.value?.select();
    copyResult.value = tm('manualCopy');
  }
}
const busy = ref(false);
const checking = ref(false);
const error = ref('');
const selectedId = { wechat: 'aw_wechat', whatsapp: 'aw_whatsapp', chatgpt: 'aw_chatgpt', gemini: 'aw_gemini' };
let generation = 0;
let timer: number | undefined;
let expires = 0;

function schedule() {
  if (current.value?.state === 'online') {
    value.value = '';
    auth.value = undefined;
    expires = 0;
    return;
  }
  if (!expires) return;
  if (current.value?.state === 'error' || current.value?.state === 'unavailable') {
    error.value = tm('failedStart');
    expires = 0;
    return;
  }
  if (Date.now() >= expires) {
    expires = 0;
    error.value = tm('timedOut');
    return;
  }
  timer = window.setTimeout(check, 3000);
}

async function check() {
  const gen = ++generation;
  window.clearTimeout(timer);
  checking.value = true;
  error.value = '';
  try {
    const result = await assistantApi.status();
    if (gen !== generation) return;
    const updated: Connections = {};
    for (const channel of channels) {
      const item = result[channel];
      if (item) updated[channel] = channel === kind.value ? item : { state: item.state };
    }
    accounts.value = updated;
    if (subscription.value && current.value?.url) auth.value = current.value;
    if (current.value?.state === 'qr' && !expires) expires = Date.now() + 180000;
    schedule();
  } catch {
    if (gen === generation) error.value = tm('connectionFailed');
  } finally {
    if (gen === generation) checking.value = false;
  }
}

async function submit(complete = false) {
  if (busy.value || (complete && !value.value.trim())) return;
  const gen = ++generation;
  window.clearTimeout(timer);
  expires = 0;
  checking.value = false;
  busy.value = true;
  error.value = '';
  if (!complete) {
    copyResult.value = '';
    auth.value = undefined;
    value.value = '';
    accounts.value[kind.value] = { state: 'connecting' };
  }
  try {
    const result = complete ? await assistantApi.complete(kind.value, value.value.trim())
      : await assistantApi.start(kind.value);
    if (gen !== generation) return;
    accounts.value[kind.value] = result;

    if (result.state === 'error' || result.state === 'unavailable') {
      error.value = tm('failedStart');
      return;
    }
    if (subscription.value && !complete) auth.value = result;
    expires = Date.now() + 180000;
    schedule();
  } catch {
    if (gen === generation) {
      if (!complete) accounts.value[kind.value] = { state: 'error' };
      error.value = tm(complete ? 'failedLogin' : 'failedStart');
    }
  } finally {
    if (gen === generation) busy.value = false;
  }
}

watch(kind, () => {
  copyResult.value = '';
  auth.value = undefined;
  value.value = '';
  accounts.value = {};
  busy.value = false;
  expires = 0;
  void check();
}, { immediate: true });
onBeforeUnmount(() => {
  window.clearTimeout(timer);
  generation++;
});
</script>

<template>
  <div class="aw-split aw-connect">
    <section class="aw-panel aw-list">
      <h2 class="mb-3">{{ tm('accounts') }}</h2>
      <RouterLink v-for="item in channels" :key="item" class="aw-select"
        :aria-current="kind === item ? 'true' : undefined"
        :to="{ path: '/assistant', query: { view: 'connect', kind: item } }">
        <ChannelIcon :kind="item" />
        <strong>{{ tm(`name.${item}`) }}</strong>
        <span :class="{ 'aw-online': accounts[item]?.state === 'online' }">
          {{ tm(`state.${(accounts[item]?.state || (checking ? 'loading' : 'unknown'))}`) }}
        </span>
      </RouterLink>
      <div class="aw-links">
        <p>{{ tm('accountHelp') }}</p>
        <RouterLink to="/assistant?view=models">{{ tm('tabs.models') }}</RouterLink>
      </div>
    </section>
    <section class="aw-panel aw-pair">
      <div class="aw-line">
        <h2>{{ tm(`name.${kind}`) }}</h2>
        <v-btn :aria-label="tm('refresh')" variant="text" size="42" rounded="circle"
          :loading="checking" :disabled="busy" @click="check"><RefreshCw :size="19" /></v-btn>
      </div>
      <p>{{ tm(subscription ? 'modelId' : 'platform_id') }} · {{ selectedId[kind] }}</p>
      <v-alert v-if="error" type="warning" role="alert" variant="tonal" class="my-3">{{ error }}</v-alert>
      <div class="aw-steps" aria-live="polite">
        <template v-if="current?.state === 'online'">
          <h3 class="aw-online">{{ tm('state.online') }}</h3>
          <p>{{ tm(subscription ? 'useModel' : 'usePlatform') }}</p>
          <v-btn to="/assistant?view=rules" color="primary" variant="flat" rounded="pill">{{ tm('tabs.rules') }}</v-btn>
        </template>
        <template v-else>
          <p v-if="current?.state === 'unavailable'">{{ tm('needs.' + kind) }}</p>
          <h3>{{ tm(subscription ? 'subscription' : 'pair') }}</h3>
          <p>{{ tm(`guide.${kind}`) }}</p>
          <img v-if="qr && !subscription" :src="qr" class="aw-qr" :alt="tm('scan')" />
          <template v-if="subscription && auth">
            <p v-if="auth.code"><code>{{ auth.code }}</code></p>
            <div v-if="authUrl" class="aw-url">
              <label for="sign-in-url">{{ tm('authUrl') }}</label>
              <input id="sign-in-url" ref="linkField" :value="authUrl" readonly @focus="linkField?.select()" />
              <v-btn variant="tonal" rounded="pill" color="primary" @click="copyLink">
                <Copy :size="17" class="mr-2" />{{ tm('copyLink') }}
              </v-btn>
              <p v-if="copyResult" role="status">{{ copyResult }}</p>
            </div>
            <v-text-field v-model="value" maxlength="16384" :label="tm(kind === 'chatgpt' ? 'callback' : 'authCode')" autocomplete="off" type="password" :disabled="busy"
              hide-details variant="outlined" class="aw-callback" @keydown.enter.prevent="submit(true)" />
            <v-btn rounded="pill" color="primary" variant="flat" :loading="busy" :disabled="!value.trim()" @click="submit(true)">
              {{ tm('finish') }}
            </v-btn>
          </template>
          <v-btn :variant="auth || qr ? 'text' : 'flat'" rounded="pill" color="primary" :loading="busy && !value"
            :disabled="busy" @click="submit()">
            {{ tm(auth || qr ? 'restart' : kind === 'chatgpt' ? 'continueChatGPT' : subscription ? 'startLogin' : 'startPair') }}
          </v-btn>
          <small v-if="current && current.state !== 'error'">{{ tm(`state.${current.state}`) }}</small>
        </template>
      </div>
    </section>
  </div>
</template>
