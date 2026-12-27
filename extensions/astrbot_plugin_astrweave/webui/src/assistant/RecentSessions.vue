<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { Check, MessageSquare, RefreshCw, Users } from '@lucide/vue';
import { locale, tm } from '../i18n';
import { assistantApi, onVisibility, type Recent, type RecentSession, type Rule } from './api';

const props = defineProps<{ disabled: boolean; draft: Rule; rules: Rule[] }>();
const emit = defineEmits<{ choose: [session: RecentSession] }>();
const recent = ref<Recent>();
const chats = ref(false);
const request = ref<'chats' | 'start' | 'poll'>();
const error = ref('');
const now = ref(Date.now());
const expired = ref(false);
const remaining = computed(() => Math.max(0, Math.ceil(((recent.value?.expires_at ?? 0) * 1000 - now.value) / 1000)));
const active = computed(() => !!recent.value?.code && remaining.value > 0);
const sessions = computed(() => !recent.value || !(chats.value || active.value) ? [] :
  recent.value.sessions.filter(session => session.platform_id === 'aw_whatsapp' &&
    session.session_id.trim() && session.session_id.trim() !== '*').slice(0, 20));
let timer: number | undefined;
let tick: number | undefined;
let disposed = false;

async function load(source: 'chats' | 'start' | 'poll') {
  if (document.hidden || request.value || (source !== 'poll' && props.disabled)) return;
  request.value = source;
  window.clearTimeout(timer);
  try {
    // Synced chat metadata is requested only after a click. Never poll it.
    const data = await (source === 'chats' ? assistantApi.chats()
      : source === 'start' ? assistantApi.match() : assistantApi.recent());
    if (disposed || document.hidden) return;
    now.value = Date.now();
    chats.value = source === 'chats';
    expired.value = !chats.value && !data.code && (expired.value || !!recent.value?.code);
    recent.value = data;
    error.value = '';
    if (active.value && !chats.value && !sessions.value.length) timer = window.setTimeout(() => load('poll'), 3000);
  } catch {
    error.value = source === 'chats' ? 'recentChatsError' : source === 'start' ? 'recentStartError' : 'recentReadError';
    recent.value = undefined;
    chats.value = source === 'chats';
  } finally {
    request.value = undefined;
  }
}

function choose(session: RecentSession) {
  if (props.disabled || request.value || !recent.value) return;
  if (!chats.value && recent.value.expires_at * 1000 <= Date.now()) return;
  emit('choose', { ...session, lease: recent.value.lease });
}

onVisibility(visible => {
  window.clearTimeout(timer);
  recent.value = undefined;
  if (visible && !chats.value) void load('poll');
});
onMounted(() => {
  void load('poll');
  tick = window.setInterval(() => {
    now.value = Date.now();
    if (recent.value?.code && !active.value) {
      expired.value = true;
      recent.value = undefined;
      window.clearTimeout(timer);
    }
  }, 1000);
});
onBeforeUnmount(() => {
  disposed = true;
  window.clearInterval(tick);
  window.clearTimeout(timer);
});
</script>

<template>
  <section class="aw-recent">
    <div class="aw-line">
      <h3>{{ tm('recent') }}</h3>
      <v-btn :aria-label="tm('refresh')" :disabled="!!request || disabled" variant="text" size="40"
        rounded="circle" @click="load(chats ? 'chats' : 'poll')"><RefreshCw :size="17" /></v-btn>
    </div>
    <p>{{ tm('recentHelp') }}</p>
    <div class="aw-actions my-3">
      <v-btn :disabled="disabled || !!request" :loading="request === 'start'"
        :variant="active ? 'text' : 'tonal'" color="primary" @click="load('start')">
        {{ tm(active || expired ? 'replaceCode' : 'getCode') }}
      </v-btn>
      <v-btn :disabled="disabled || !!request" :loading="request === 'chats'"
        variant="outlined" color="primary" @click="load('chats')">{{ tm('recentChats') }}</v-btn>
    </div>
    <p>{{ tm('recentPrivacy') }}</p>
    <p v-if="error" role="alert" class="text-error mt-2">{{ tm(error) }}</p>
    <template v-else-if="active && recent">
      <div class="aw-code">
        <strong>{{ recent.code }}</strong>
        <small>{{ tm('expiresIn', {seconds: remaining}) }}</small>
      </div>
      <p>{{ tm('codeScope') }}</p>
    </template>
    <p v-else-if="expired" class="mt-2" role="status">{{ tm('codeExpired') }}</p>
    <p v-if="recent && (chats || active)" role="status" class="mt-2">
      {{ tm(sessions.length ? 'chooseRecent' : chats ? 'emptyChats' : 'waitingRecent') }}
    </p>
    <div v-if="sessions.length" class="aw-matches">
      <button v-for="session in sessions" :key="session.session_id" type="button" class="aw-match"
        :aria-pressed="draft.platform_id === session.platform_id && draft.session_id === session.session_id"
        :disabled="disabled || !!request" @click="choose(session)">
        <component :is="session.private ? MessageSquare : Users" :size="19" />
        <span>
          <strong>{{ tm(session.private ? 'private' : 'group') }} · {{ session.name || session.session_id }}</strong>
          <small v-if="session.name">{{ session.session_id }}</small>
          <small v-if="session.received_at">{{ new Date(session.received_at * 1000).toLocaleString(locale) }}</small>
        </span>
        <Check v-if="draft.platform_id === session.platform_id && draft.session_id === session.session_id" :size="20" />
        <span v-else>{{ tm(rules.some(rule => rule.platform_id === session.platform_id &&
          rule.session_id === session.session_id) ? 'editRule' : 'choose') }}</span>
      </button>
    </div>
  </section>
</template>
