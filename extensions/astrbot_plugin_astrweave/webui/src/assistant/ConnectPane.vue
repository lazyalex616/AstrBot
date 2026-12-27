<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { RefreshCw } from '@lucide/vue';
import { locale, tm } from '../i18n';
import { assistantApi, channels, connectionLabel, onVisibility, type Connections, type Pairing } from './api';
import ChannelIcon from './ChannelIcon.vue';
import SelectableLink from './SelectableLink.vue';

const props = defineProps<{ providers: string[]; loading: boolean }>();
const emit = defineEmits<{ refresh: [] }>();
const route = useRoute();
const kind = computed(() => channels.find(it => it === route.query.kind) ?? 'whatsapp');
const google = computed(() => kind.value === 'gemini');
const subscription = computed(() => google.value || kind.value === 'chatgpt');
const accounts = ref<Connections>({});
const current = computed(() => accounts.value[kind.value]);
const review = computed(() => kind.value === 'wechat' && current.value?.reason === 'needs_review');
const stage = computed(() => google.value ? current.value?.stage : undefined);
const owned = computed(() => current.value?.owned === true);
const elsewhere = computed(() => google.value && (stage.value === 'busy' ||
  (current.value?.owned === false && ['pending', 'connecting'].includes(current.value?.state))));
const verified = computed(() => current.value?.state === 'online' && (!google.value || stage.value === 'ready'));
const selectedId = computed(() => google.value ? current.value?.provider_id :
  `aw_${kind.value}`);
const available = computed(() => !!selectedId.value && props.providers.includes(selectedId.value));
const accepted = ref(false);
const selectedModel = ref('');
const editingModel = ref(false);
const pickingModel = computed(() => owned.value &&
  (stage.value === 'select' || (stage.value === 'ready' && editingModel.value)));
const checkingGoogle = computed(() => stage.value === 'checking' ||
  (stage.value === 'login' && current.value?.state === 'pending'));
const useTools = ref(false);
const validModel = computed(() => current.value?.models?.some(m => m.id === selectedModel.value));
const value = ref('');
const authUrl = computed(() => {
  const source = current.value?.url;
  if (!source || current.value?.state !== 'pending' || (google.value && (!owned.value || stage.value !== 'waiting'))) return '';
  try {
    const url = new URL(source);
    return url.protocol === 'https:' ? url.href : '';
  } catch {
    return '';
  }
});
const canFinish = computed(() => subscription.value && !elsewhere.value && !!authUrl.value);
const now = ref(Date.now());
const seconds = computed(() => Math.max(0, Math.ceil(((current.value?.expires_at ?? 0) * 1000 - now.value) / 1000)));
const expiredQr = computed(() => current.value?.state === 'qr' &&
  current.value.expires_at !== undefined && seconds.value === 0);
const qr = computed(() => {
  const source = current.value?.qr;
  return current.value?.state === 'qr' && !expiredQr.value && source?.startsWith('data:image/png;base64,') ? source : '';
});
type Action = 'start' | 'relogin' | 'finish' | 'select';
const busy = ref<Action>();
const checking = ref(false);
const error = ref('');
const timedOut = ref(false);
let generation = 0;
let timer: number | undefined;
let deadline = 0;
const tick = window.setInterval(() => { now.value = Date.now(); }, 1000);

function acceptState(data: Pairing) {
  const old = current.value;
  const wasReady = verified.value;
  const changed = old?.provider_id !== data.provider_id || old?.model !== data.model;
  now.value = Date.now();
  accounts.value[kind.value] = data;
  if (data.stage !== 'risk' || data.risk_version !== old?.risk_version) accepted.value = false;
  if (!verified.value || !data.owned) editingModel.value = false;
  if (!validModel.value || !pickingModel.value || changed) {
    selectedModel.value = data.models?.some(m => m.id === data.model) ? data.model! : '';
    useTools.value = !!data.tools;
  }
  if (!data.tools_available) useTools.value = false;
  if (!canFinish.value || old?.url !== data.url || old?.attempt !== data.attempt) value.value = '';
  if (verified.value) {
    deadline = 0;
    if (!wasReady || changed) emit('refresh');
    timer = window.setTimeout(check, 30000);
    return;
  }
  const pending = google.value
    ? checkingGoogle.value || stage.value === 'waiting' || elsewhere.value
    : ['qr', 'connecting', 'pending'].includes(data.state);
  if (!pending) {
    deadline = 0;
    return;
  }
  if (!deadline) deadline = Date.now() + (kind.value === 'wechat' ? 900000 : subscription.value ? 600000 : 180000);
  if (Date.now() >= deadline) {
    timedOut.value = true;
    return;
  }
  timer = window.setTimeout(() => check(), 3000);
}

async function check(manual = false, failure = '') {
  if (busy.value || checking.value || document.hidden) return;
  const gen = ++generation;
  window.clearTimeout(timer);
  if (manual) {
    deadline = 0;
    timedOut.value = false;
  }
  checking.value = true;
  error.value = '';
  try {
    const result = await assistantApi.status(kind.value);
    if (gen !== generation) return;
    for (const channel of channels) {
      if (channel !== kind.value) accounts.value[channel] = result[channel];
    }
    const item = result[kind.value];
    if (!item) throw new Error('Missing connection');
    acceptState(item);
    if (failure && !verified.value && !elsewhere.value && !checkingGoogle.value) error.value = failure;
  } catch {
    if (gen !== generation) return;
    accounts.value = {};
    value.value = '';
    error.value = 'connectionFailed';
    timer = window.setTimeout(check, 15000);
  } finally {
    if (gen === generation) checking.value = false;
  }
}

async function submit(action: Action) {
  if (busy.value || elsewhere.value || review.value || document.hidden) return;
  if (action === 'finish' && (!canFinish.value || !value.value.trim())) return;
  if (action === 'select' && (!pickingModel.value || !validModel.value)) return;
  const risk = google.value && stage.value === 'risk';
  if (risk && (!accepted.value || !current.value?.risk_version || !owned.value)) return;
  const gen = ++generation;
  window.clearTimeout(timer);
  deadline = 0;
  timedOut.value = false;
  checking.value = false;
  busy.value = action;
  error.value = '';
  try {
    let result: Pairing;
    if (action === 'finish') result = await assistantApi.complete(kind.value, value.value.trim(), current.value?.attempt);
    else if (action === 'select') result = await assistantApi.selectModel(selectedModel.value, useTools.value);
    else {
      const options = risk ? { accepted: true as const, risk_version: current.value!.risk_version! } :
        action === 'relogin' ? { relogin: true as const } : undefined;
      result = await assistantApi.start(kind.value, options);
    }
    if (gen !== generation || document.hidden) return;
    value.value = '';
    if (action === 'select') editingModel.value = false;
    acceptState(result);
    if (result.state === 'error' || result.state === 'unavailable') error.value = 'failedStart';
  } catch {
    if (gen === generation) {
      // A lost reply can follow a successful login. Read state before offering a retry.
      const failure = action === 'finish' ? 'failedLogin' : action === 'select' ? 'failedModel' : 'failedStart';
      busy.value = undefined;
      await check(true, failure);
    }
  } finally {
    if (gen === generation) busy.value = undefined;
  }
}

onVisibility(visible => {
  if (visible) return void check();
  window.clearTimeout(timer);
  value.value = '';
  accounts.value = {};
  if (!busy.value) {
    generation++;
    checking.value = false;
  }
});
watch(kind, () => {
  generation++;
  editingModel.value = accepted.value = useTools.value = false;
  selectedModel.value = value.value = '';
  busy.value = undefined;
  checking.value = false;
  accounts.value = {};
  void check(true);
}, { immediate: true });
onBeforeUnmount(() => {
  window.clearInterval(tick);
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
        <strong>{{ tm('name.' + item) }}</strong>
        <span :class="{ 'aw-online': accounts[item]?.state === 'online' }">
          {{ tm(!accounts[item] && checking ? 'state.loading' : connectionLabel(item, accounts[item])) }}
        </span>
      </RouterLink>
      <div class="aw-links">
        <p>{{ tm('accountHelp') }}</p>
        <RouterLink to="/assistant?view=models">{{ tm('tabs.models') }}</RouterLink>
      </div>
    </section>
    <section class="aw-panel aw-pair">
      <div class="aw-line">
        <h2>{{ tm('name.' + kind) }}</h2>
        <v-btn :aria-label="tm('refresh')" variant="text" size="42" rounded="circle"
          :loading="checking" :disabled="!!busy" @click="check(true)"><RefreshCw :size="19" /></v-btn>
      </div>
      <p v-if="selectedId">{{ tm(subscription ? 'modelId' : 'platform_id') }} · {{ selectedId }}</p>
      <p v-else-if="google">{{ tm('googleIntro') }}</p>
      <v-alert v-if="!review && (error || timedOut)" type="warning" role="alert" variant="tonal" class="my-3">
        {{ tm(error || 'timedOut') }}
        <v-btn variant="text" :disabled="!!busy" @click="check(true)">{{ tm('refresh') }}</v-btn>
      </v-alert>
      <div v-if="current" class="aw-steps">
        <h3 role="status" :class="{ 'aw-online': verified }">
          {{ tm(expiredQr ? 'qrExpired' : elsewhere ? 'googleStage.busy' : connectionLabel(kind, current)) }}
        </h3>
        <v-alert v-if="review" type="warning" role="alert" variant="tonal">{{ tm('wechatReview') }}</v-alert>
        <template v-else-if="current.state === 'unavailable'">
          <p>{{ tm('needs.' + kind) }}</p>
          <v-btn v-if="kind === 'whatsapp'" color="primary" variant="tonal"
            :loading="busy === 'start'" :disabled="!!busy" @click="submit('start')">{{ tm('retryQr') }}</v-btn>
        </template>
        <template v-else-if="verified && !pickingModel">
          <p v-if="current.model">{{ tm('chosenModel') }} · {{ current.model }}</p>
          <p>{{ tm(subscription ? 'checkModel' : kind === 'whatsapp' ? 'waNext' : 'usePlatform') }}</p>
          <template v-if="subscription">
            <p v-if="!loading && !available" class="text-error">{{ tm('providerMissing') }}</p>
            <p v-if="current.quota">{{ tm('quota.' + current.quota.state) }}
              <span v-if="current.quota.remaining_percent != null"> · {{ current.quota.remaining_percent }}%</span>
              <span v-if="current.quota.reset_at"> · {{ tm('resetAt') }} {{ new Date(current.quota.reset_at).toLocaleString(locale) }}</span>
            </p>
            <v-btn v-if="available" :to="{ path: '/assistant', query: { view: 'rules', new: '1', provider: selectedId } }"
              color="primary" variant="flat">{{ tm('useProvider') }}</v-btn>
            <v-btn :loading="loading" variant="tonal" color="primary" @click="emit('refresh')">
              {{ tm('reloadProviders') }}
            </v-btn>
            <v-btn v-if="google && owned && current.models?.length" :disabled="!!busy" variant="text"
              color="primary" @click="editingModel = true">{{ tm('chooseAnother') }}</v-btn>
            <v-btn v-if="google" :loading="busy === 'start'" :disabled="!!busy"
              variant="text" color="primary" @click="submit('start')">{{ tm('changeGoogle') }}</v-btn>
          </template>
          <template v-else>
            <v-btn v-if="kind === 'whatsapp'" to="/assistant?view=connect&kind=gemini" color="primary"
              variant="flat">{{ tm('connectGoogle') }}</v-btn>
            <v-btn :to="{ path: '/assistant', query: { view: 'rules', new: '1', platform: selectedId } }" color="primary" variant="tonal">{{ tm('addRule') }}</v-btn>
          </template>
        </template>
        <template v-else-if="!subscription">
          <p>{{ tm('guide.' + kind) }}</p>
          <template v-if="qr && !timedOut">
            <img :src="qr" class="aw-qr" :alt="tm('scan')" />
            <small v-if="current.expires_at">{{ tm('expiresIn', {seconds}) }}</small>
          </template>
          <p v-if="expiredQr">{{ tm('waitNewQr') }}</p>
          <v-progress-linear v-if="current.state === 'connecting' && !timedOut" indeterminate color="primary" />
          <v-btn v-if="(!qr && current.state !== 'connecting') || error || timedOut"
            color="primary" variant="flat" :loading="busy === 'start'" :disabled="!!busy" @click="submit('start')">
            {{ tm(current.reason === 'logged_out' ? 'linkOriginal' : expiredQr || current.state === 'error' || timedOut ? 'retryQr' : 'startPair') }}
          </v-btn>
        </template>
        <template v-else-if="elsewhere">
          <p>{{ tm('otherLogin') }}</p>
        </template>
        <template v-else-if="stage === 'risk'">
          <p>{{ tm('termsAbout') }}</p>
          <SelectableLink v-if="current.terms_url" :url="current.terms_url" :label="tm('terms')" :button="tm('copyTerms')" />
          <v-checkbox v-model="accepted" :label="tm('ack')" :disabled="!!busy" />
          <v-btn variant="flat" color="primary" :loading="busy === 'start'"
            :disabled="!accepted || !owned || !!busy" @click="submit('start')">{{ tm('acceptStart') }}</v-btn>
        </template>
        <template v-else-if="pickingModel">
          <p>{{ tm('pickModel') }}</p>
          <v-btn v-if="editingModel" variant="text" :disabled="!!busy" @click="editingModel = false; selectedModel = ''; useTools = false">{{ tm('cancel') }}</v-btn>
          <v-radio-group v-model="selectedModel" class="aw-catalog" :disabled="!!busy">
            <v-radio v-for="model in current.models" :key="model.id" :value="model.id">
              <template #label><span>{{ model.label || model.id }}<span v-if="model.pro && !/pro/i.test(model.label || model.id)"> · Pro</span><small v-if="model.label && model.label !== model.id">{{ model.id }}</small></span></template>
            </v-radio>
          </v-radio-group>
          <p v-if="!current.models?.length">{{ tm('emptyModels') }}</p>
          <v-checkbox v-if="current.tools_available" v-model="useTools" :label="tm('googleTools')"
            :disabled="!!busy" />
          <v-btn variant="flat" color="primary" :disabled="!validModel || !!busy"
            :loading="busy === 'select'" @click="submit('select')">{{ tm('saveModel') }}</v-btn>
          <v-btn variant="text" color="primary" :disabled="!!busy"
            :loading="busy === 'start'" @click="submit('start')">{{ tm('reloadCatalog') }}</v-btn>
        </template>
        <template v-else-if="checkingGoogle">
          <v-progress-linear v-if="!timedOut && !error" indeterminate color="primary" />
          <p>{{ tm('waitingGoogle') }}</p>
        </template>
        <template v-else-if="canFinish">
          <p>{{ tm('guide.' + kind) }}</p>
          <SelectableLink v-if="authUrl" :key="authUrl" :url="authUrl" :label="tm('authUrl')" :button="tm('copyLink')" />
          <v-text-field v-model="value" :maxlength="google ? 4096 : 16384" :label="tm(google ? 'authCode' : 'callback')"
            autocomplete="off" type="password" :disabled="!!busy" class="aw-callback"
            @keydown.enter.prevent="submit('finish')" />
          <v-btn color="primary" variant="flat" :loading="busy === 'finish'"
            :disabled="!!busy || !value.trim()" @click="submit('finish')">{{ tm('finish') }}</v-btn>
          <v-btn v-if="google" variant="text" color="primary" :disabled="!!busy"
            :loading="checking" @click="check(true)">{{ tm('refresh') }}</v-btn>
          <v-btn v-else variant="text" color="primary" :disabled="!!busy"
            :loading="busy === 'relogin'" @click="submit('relogin')">{{ tm('restart') }}</v-btn>
        </template>
        <template v-else>
          <p>{{ tm(stage === 'expired' ? 'expiredHint' : google ? 'googleLogin' : 'guide.chatgpt') }}</p>
          <v-btn color="primary" variant="flat" :loading="busy === 'start'"
            :disabled="!!busy" @click="submit('start')">
            {{ tm(google ? 'startLogin' : 'continueChatGPT') }}
          </v-btn>
        </template>
        <v-btn v-if="google && owned && ['ready', 'select', 'expired', 'failed'].includes(stage ?? '') && current.state !== 'unavailable'"
          :disabled="!!busy" :loading="busy === 'relogin'" variant="text"
          @click="submit('relogin')">{{ tm('relogin') }}</v-btn>
      </div>
      <v-progress-linear v-else-if="checking" indeterminate color="primary" class="my-4" />
    </section>
  </div>
</template>
