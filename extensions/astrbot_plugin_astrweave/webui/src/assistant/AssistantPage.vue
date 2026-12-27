<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue';
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router';
import { Activity, ArrowRight, Boxes, Cable, ChevronRight, LayoutGrid, Plus,
  RefreshCw, SlidersHorizontal, Sparkles, FlaskConical, MessageSquareText, Wrench } from '@lucide/vue';
import { locale, tm } from '../i18n';
import { assistantApi, channels, connectionLabel, type Assistant, type Connections, type Job } from './api';
import RuleEditor from './RuleEditor.vue';
import ConnectPane from './ConnectPane.vue';
import ChannelIcon from './ChannelIcon.vue';
import './workspace.css';

const route = useRoute();
const confirm = inject<(options: { message: string }) => Promise<boolean>>('$confirm')!;
const tabs = [
  { key: 'home', icon: LayoutGrid },
  { key: 'connect', icon: Cable },
  { key: 'models', icon: Boxes },
  { key: 'rules', icon: SlidersHorizontal },
  { key: 'jobs', icon: Activity },
];
const view = computed(() => tabs.find(it => it.key === route.query.view)?.key ?? 'home');
const shortcuts = [
  { key: 'providers', icon: Boxes, path: '/assistant?view=models' },
  { key: 'persona', icon: MessageSquareText, path: '/assistant?view=rules&focus=instructions' },
  { key: 'skills', icon: Wrench, path: '/assistant?view=rules&focus=abilities' },
  { key: 'testing', icon: FlaskConical, path: '/assistant?view=rules&focus=testing' },
];
const assistant = ref<Assistant>();
const connections = ref<Connections>({});
const loading = ref(false);
const connectionFailed = ref(false);
const failed = ref(false);
const publishing = ref(false);
const dirty = ref(false);
const alert = ref('');
const cancelling = ref('');
const next = computed(() => {
  if (!assistant.value) return null;
  if (!assistant.value.platforms.length) return 'platform';
  if (!assistant.value.providers.length) return 'model';
  if (!assistant.value.rules.some(rule => rule.session_id !== '*' || rule.enabled)) return 'create';
  if (!assistant.value.enabled) return 'paused';
  return assistant.value.rules.some(rule => rule.enabled) ? 'active' : 'inactive';
});
const nextPath = computed(() => {
  switch (next.value) {
    case 'platform': return '/assistant?view=connect';
    case 'model': return '/assistant?view=models';
    case 'create': return '/assistant?view=rules&new=1';
    default: return '/assistant?view=rules';
  }
});

let generation = 0;
let jobsTimer: number | undefined;
async function refresh() {
  const current = ++generation;
  window.clearTimeout(jobsTimer);
  loading.value = true;
  alert.value = '';
  const work: Promise<unknown>[] = [
    assistantApi.get().then(data => {
      if (current !== generation) return;
      assistant.value = data;
      failed.value = false;
    }).catch(() => { if (current === generation) failed.value = true; }),
  ];
  if (view.value === 'home') {
    work.push(assistantApi.status().then(data => {
      if (current !== generation) return;
      const safe: Connections = {};
      for (const kind of channels) {
        if (data[kind]) safe[kind] = { state: data[kind]!.state, stage: data[kind]!.stage };
      }
      connections.value = safe;
      connectionFailed.value = false;
    }).catch(() => {
      if (current !== generation) return;
      connections.value = {};
      connectionFailed.value = true;
    }));
  }
  await Promise.all(work);
  if (current !== generation) return;
  loading.value = false;
  if (view.value === 'jobs' && !failed.value && assistant.value?.jobs.some(j => j.state === 'running')) {
    jobsTimer = window.setTimeout(refresh, 5000);
  }
}

async function toggleAssistant() {
  if (!assistant.value || publishing.value || loading.value || dirty.value) return;
  if (!await confirm({ message: tm(assistant.value.enabled ? 'confirmOff' : 'confirmOn') })) return;
  publishing.value = true;
  alert.value = '';
  try {
    assistant.value = await assistantApi.save({ ...assistant.value, enabled: !assistant.value.enabled });
  } catch {
    alert.value = tm('saveFailed');
  } finally {
    publishing.value = false;
  }
}

async function cancel(job: Job) {
  if (cancelling.value || !await confirm({ message: tm('cancelConfirm') })) return;
  cancelling.value = job.id;
  window.clearTimeout(jobsTimer);
  try {
    await assistantApi.cancel(job.id);
    await refresh();
  } catch {
    alert.value = tm('cancelFailed');
  } finally {
    cancelling.value = '';
  }
}

function guard() {
  if (publishing.value || cancelling.value) return false;
  return !dirty.value || confirm({ message: tm('discard') });
}
onBeforeRouteLeave(guard);
onBeforeRouteUpdate(guard);
watch(view, () => {
  dirty.value = false;
  window.scrollTo(0, 0);
  void refresh();
}, { immediate: true });

onBeforeUnmount(() => {
  generation++;
  window.clearTimeout(jobsTimer);
});
</script>

<template>
  <div class="weave">
    <header class="aw-line aw-top">
      <h1 class="aw-line"><img src="/icon.svg" alt="" width="30" height="30" />{{ tm('title') }}</h1>
      <div class="aw-line">
        <v-btn v-if="view !== 'connect'" :aria-label="tm('refresh')" variant="text" size="42"
          rounded="circle" :disabled="dirty || publishing || !!cancelling" :loading="loading" @click="refresh">
          <RefreshCw :size="19" />
        </v-btn>
        <v-switch v-if="assistant" :model-value="assistant.enabled" :loading="publishing"
          :disabled="loading || failed || dirty || publishing || !!cancelling"
          :label="tm(assistant.enabled ? 'enabled' : 'disabled')" color="primary" inset
          hide-details density="compact" @update:model-value="toggleAssistant" />
      </div>
    </header>
    <nav class="aw-tabs" :aria-label="tm('title')">
      <RouterLink v-for="tab in tabs" :key="tab.key" :aria-current="view === tab.key ? 'page' : undefined"
        :to="{ path: '/assistant', query: tab.key === 'home' ? {} : { view: tab.key } }">
        <component :is="tab.icon" :size="18" />{{ tm(`tabs.${tab.key}`) }}
      </RouterLink>
    </nav>
    <v-alert v-if="alert || failed" variant="tonal" type="error" class="mb-4" role="alert">
      {{ alert || tm('loadFailed') }}
      <v-btn v-if="!dirty" variant="text" :loading="loading" @click="refresh">{{ tm('refresh') }}</v-btn>
    </v-alert>
    <v-progress-linear v-if="loading && !assistant" indeterminate color="primary" />
    <template v-if="view === 'home'">
      <div class="aw-feed">
        <section class="aw-hero">
          <div class="aw-feature-mark">
            <Cable v-if="next === 'platform'" :size="28" />
            <Boxes v-else-if="next === 'model'" :size="28" />
            <SlidersHorizontal v-else :size="28" />
          </div>
          <template v-if="next">
            <h2>{{ tm(`next.${next}`) }}</h2>
            <p>{{ tm(`hint.${next}`) }}</p>
            <v-btn :to="nextPath" rounded="pill" color="primary" height="44" variant="flat">
              {{ tm(`action.${next}`) }}<ArrowRight :size="18" class="ml-2" />
            </v-btn>
          </template>
          <template v-else-if="failed">
            <h2>{{ tm("title") }}</h2>
            <v-btn variant="tonal" rounded="pill" @click="refresh">{{ tm("refresh") }}</v-btn>
          </template>
        </section>
        <section class="aw-panel aw-accounts">
          <h2>{{ tm('accounts') }}</h2>
          <p v-if="connectionFailed" role="alert">{{ tm('connectionFailed') }}</p>
          <RouterLink v-for="kind in channels" :key="kind" class="aw-row"
            :to="{ path: '/assistant', query: { view: 'connect', kind } }">
            <ChannelIcon :kind="kind" />
            <span>{{ tm(`name.${kind}`) }}</span>
            <small :class="{ 'aw-online': connections[kind]?.state === 'online' }">
              {{ tm(!connections[kind] && loading ? 'state.loading' : connectionLabel(kind, connections[kind])) }}
            </small>
            <ChevronRight :size="17" />
          </RouterLink>
        </section>
      </div>
      <section class="aw-section">
        <h2>{{ tm('configure') }}</h2>
        <div class="aw-shortcuts">
          <RouterLink v-for="item in shortcuts" :key="item.key" class="aw-panel aw-shortcut" :to="item.path">
            <div class="aw-line"><component :is="item.icon" :size="23" /><ChevronRight :size="18" /></div>
            <h3>{{ tm(`feature.${item.key}`) }}</h3>
            <p>{{ tm(`about.${item.key}`) }}</p>
          </RouterLink>
        </div>
      </section>
      <section v-if="assistant" class="aw-section">
        <div class="aw-line">
          <h2>{{ tm('tabs.rules') }}</h2>
          <v-btn rounded="pill" variant="text" color="primary" to="/assistant?view=rules&new=1">
            <Plus :size="18" class="mr-1" />{{ tm('addRule') }}
          </v-btn>
        </div>
        <p v-if="!assistant.rules.length">{{ tm('noRules') }}</p>
        <RouterLink v-for="(rule, i) in assistant.rules.slice(0, 4)" :key="i" class="aw-row"
          :to="{ path: '/assistant', query: { view: 'rules', index: i } }">
          <Sparkles :size="19" />{{ rule.platform_id }} · {{ rule.session_id }}
          <small>{{ tm(rule.enabled ? 'ruleOn' : 'ruleOff') }}</small>
          <ChevronRight :size="18" />
        </RouterLink>
      </section>
    </template>
    <ConnectPane v-else-if="view === 'connect'" :providers="assistant?.providers ?? []" :loading="loading" @refresh="refresh" />
    <section v-else-if="view === 'models' && assistant" class="aw-split aw-models">
      <aside class="aw-panel">
        <h2>{{ tm('modelSetup') }}</h2>
        <p class="mt-3">{{ tm('providerGuide') }}</p>
        <v-btn to="/assistant?view=connect&kind=gemini" class="mt-4" rounded="pill" variant="tonal" color="primary">
          {{ tm('subscriptions') }}
        </v-btn>
      </aside>
      <div class="aw-panel">
        <h2>{{ tm('availableModels') }}</h2>
        <p class="mt-2">{{ tm('catalogHint') }}</p>
        <p class="mt-3" v-if="!assistant.providers.length">{{ tm('emptyModels') }}</p>
        <div v-for="provider in assistant.provider_details" class="aw-row aw-job" :key="provider.id">
          <div>
            <strong>{{ provider.id }}</strong>
            <p>{{ [provider.type, provider.model, provider.drawing ? tm('feature.drawing') : ''].filter(Boolean).join(' · ') }}</p>
          </div>
          <v-btn class="ml-auto" rounded="pill" variant="tonal" color="primary"
            :to="{ path: '/assistant', query: { view: 'rules', new: '1', provider: provider.id } }">
            {{ tm('useProvider') }}
          </v-btn>
        </div>
        <p class="mt-3">{{ tm('agentHelp') }}</p>
      </div>
    </section>
    <RuleEditor v-else-if="view === 'rules' && assistant" :assistant="assistant" :disabled="loading || failed || publishing"
      @saved="assistant = $event" @dirty="dirty = $event" @busy="publishing = $event" @refresh="refresh" />
    <section v-else-if="view === 'jobs' && assistant" class="aw-panel">
      <h2>{{ tm('history') }}</h2>
      <p v-if="!assistant.jobs.length" class="mt-3">{{ tm('emptyJobs') }}</p>
      <div v-for="job in assistant.jobs" :key="job.id" class="aw-row aw-job">
        <div>
          <strong>{{ job.platform_id }} · {{ job.session_id }}</strong>
          <p>{{ new Date(job.started_at * 1000).toLocaleString(locale) }}</p>
        </div>
        <small>{{ tm(`job.${job.state}`) }}</small>
        <v-btn v-if="job.state === 'running'" rounded="pill" variant="tonal" color="error"
          :loading="cancelling === job.id" :disabled="!!cancelling" @click="cancel(job)">{{ tm('cancelJob') }}</v-btn>
      </div>
    </section>
  </div>
</template>
