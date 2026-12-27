<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { ArrowLeft, Check, Plus } from '@lucide/vue';
import RuleTrial from './RuleTrial.vue';
import RecentSessions from './RecentSessions.vue';
import { tm } from '../i18n';
import { assistantApi, type Assistant, type RecentSession, type Rule } from './api';

const props = defineProps<{ assistant: Assistant; disabled: boolean }>();
const emit = defineEmits<{
  saved: [value: Assistant];
  dirty: [value: boolean];
  busy: [value: boolean];
  refresh: [];
}>();
const route = useRoute();
const confirm = inject<(options: { message: string }) => Promise<boolean>>('$confirm')!;
const draft = ref<Rule>();
const previous = ref('');
const selected = ref(-1);
const manual = ref(false);
const matched = ref<RecentSession>();
const showEditor = ref(false);
const message = ref('');
const error = ref('');
const conflict = ref(false);
const saving = ref(false);
const editor = ref<HTMLElement>();
const list = ref<HTMLElement>();
const sources = ['provider_id', 'persona_id'] as const;
const modes = ['mention','aware','chat'] as const;
const tags = ['keywords', 'allow_users', 'deny_users'] as const;
const capabilities = ['skills', 'tools'] as const;
const flags = ['drawing', 'memory', 'quote'] as const;
const dirty = computed(() => !!draft.value && previous.value !== JSON.stringify(draft.value));
const candidates = computed(() => Array.from(new Set([
  ...props.assistant.platforms, ...props.assistant.rules.map(rule => rule.platform_id),
])));
const validation = computed(() => {
  const value = draft.value;
  if (!value) return '';
  if (!value.platform_id?.trim() || !value.session_id?.trim()) return tm('required');
  if (props.assistant.rules.some((r, i) => i !== selected.value &&
    r.platform_id === value.platform_id.trim() && r.session_id === value.session_id.trim())) return tm('duplicate');
  if (![value.context_limit, value.timeout_seconds].every(Number.isInteger) ||
    value.context_limit < 0 || value.context_limit > 100 ||
    value.timeout_seconds < 10 || value.timeout_seconds > 900) return tm('limits');
  return '';
});

function select(index: number, open = true) {
  selected.value = index;
  manual.value = false;
  matched.value = undefined;
  const original = props.assistant.rules[index];
  draft.value = original ? JSON.parse(JSON.stringify(original)) : {
    platform_id: candidates.value[0] || '', session_id: '', enabled: false, mode: 'mention',
    instructions: '', keywords: [], allow_users: [], deny_users: [], persona_id: '',
    provider_id: props.assistant.providers.find(id => id === route.query.provider) || '',
    skills: [], tools: [], drawing: false, memory: false, quote: true,
    context_limit: 20, timeout_seconds: 180,
  };
  previous.value = JSON.stringify(draft.value);
  showEditor.value = open;
  error.value = message.value = '';
  conflict.value = false;
  if (open) nextTick(() => editor.value?.focus({ preventScroll: true }));
}

async function choose(index: number) {
  if (index === selected.value && dirty.value) {
    showEditor.value = true;
    await nextTick();
    editor.value?.focus({ preventScroll: true });
    editor.value?.scrollIntoView({ block: 'start' });
    return;
  }
  if (dirty.value && !await confirm({ message: tm('discard') })) return;
  select(index);
  await nextTick();
  editor.value?.scrollIntoView({ block: 'start' });
}

async function chooseSession(session: RecentSession) {
  if (props.disabled || session.platform_id !== 'aw_whatsapp' || !session.session_id || session.session_id === '*') return;
  const index = props.assistant.rules.findIndex(item =>
    item.platform_id === session.platform_id && item.session_id === session.session_id);
  if (index >= 0) {
    if (index !== selected.value && dirty.value && !await confirm({ message: tm('discard') })) return;
    if (index !== selected.value) select(index);
  } else {
    if (selected.value >= 0) {
      if (dirty.value && !await confirm({ message: tm('discard') })) return;
      const provider = draft.value?.provider_id;
      select(-1);
      if (provider) draft.value!.provider_id = provider;
    }
    draft.value!.platform_id = session.platform_id;
    draft.value!.session_id = session.session_id;
  }
  manual.value = false;
  matched.value = session;
  await nextTick();
  editor.value?.querySelector('.aw-target')?.scrollIntoView({ block: 'nearest' });
}

function protect(event: BeforeUnloadEvent) {
  event.preventDefault();
  event.returnValue = '';
}
watch(dirty, value => {
  emit('dirty', value);
  if (value) window.addEventListener('beforeunload', protect);
  else window.removeEventListener('beforeunload', protect);
});
onBeforeUnmount(() => window.removeEventListener('beforeunload', protect));
watch(() => [route.query.index, route.query.new], () => {
  const index = Number(route.query.index);
  const pick = Number.isInteger(index) && props.assistant.rules[index];
  const firstExact = props.assistant.rules.findIndex(r => r.session_id !== '*');
  const whatsappRule = props.assistant.rules.findIndex(rule => rule.platform_id === 'aw_whatsapp');
  const first = route.query.focus && firstExact < 0 && props.assistant.rules.length
    ? Math.max(0, whatsappRule) : firstExact;
  select(route.query.new ? -1 : pick ? index : first, !!(route.query.focus || route.query.new || pick || first < 0));
  nextTick(() => {
    const key = route.query.focus;
    if (key === "testing" || key === "instructions" || key === "abilities") {
      editor.value?.querySelector("." + key)?.scrollIntoView({ block: "start" });
    }
  });
}, { immediate: true });
watch(() => props.assistant, value => {
  if (saving.value || dirty.value) return;
  const index = value.rules.findIndex(r =>
    r.platform_id === draft.value?.platform_id && r.session_id === draft.value?.session_id);
  select(selected.value < 0 ? -1 : index >= 0 ? index : value.rules.length ? 0 : -1, showEditor.value);
});

async function submit(action: 'save' | 'delete' | 'clear') {
  const value = draft.value;
  if (!value || saving.value || props.disabled) return;
  if (action === 'save' && (validation.value || conflict.value || !dirty.value)) return;
  if (action !== 'save' && selected.value < 0) return;
  if (action === 'clear' && dirty.value) return;
  const original = props.assistant.rules[selected.value];
  if (action === 'save' && value.enabled && value.session_id.trim() === '*' &&
    (!original?.enabled || original.session_id !== '*' || original.platform_id !== value.platform_id.trim()) &&
    !await confirm({ message: tm('confirmWildcard', { platform: value.platform_id.trim() }) })) return;
  const prompt = action === 'delete' ? 'confirmDelete' : action === 'clear'
    ? value.session_id === '*' ? 'confirmClearAll' : 'confirmClear' : '';
  if (prompt) {
    const { platform_id, session_id } = props.assistant.rules[selected.value];
    if (!await confirm({ message: tm(prompt, { platform_id, session_id }) })) return;
  }
  saving.value = true;
  emit('busy', true);
  error.value = message.value = '';
  try {
    if (action === 'clear') {
      await assistantApi.clear(value);
      message.value = tm('cleared');
      return;
    }
    const rules = [...props.assistant.rules];
    let index = selected.value;
    if (action === 'delete') {
      rules.splice(index, 1);
      index = rules.length ? 0 : -1;
    } else {
      if (index < 0) index = rules.length;
      rules[index] = { ...value, platform_id: value.platform_id.trim(), session_id: value.session_id.trim() };
    }
    const saved = await assistantApi.save({ ...props.assistant, rules });
    emit('saved', saved);
    await nextTick();
    select(index, action !== 'delete' || index < 0);
    message.value = tm(action === 'delete' ? 'deleted' : 'saved');
  } catch (err) {
    conflict.value = err instanceof Error && err.message.includes("Settings changed");
    error.value = tm(conflict.value ? 'conflict' : action === 'clear' ? 'clearFailed' : 'saveFailed');
  } finally {
    saving.value = false;
    emit('busy', false);
  }
}

async function reload() {
  if (dirty.value && !await confirm({ message: tm('discard') })) return;
  select(selected.value);
  emit('refresh');
}
</script>

<template>
  <div class="aw-split aw-rules" :class="{ 'aw-show-editor': showEditor }">
    <section ref="list" class="aw-panel aw-list" tabindex="-1">
      <div class="aw-line">
        <h2>{{ tm('tabs.rules') }}</h2>
        <v-btn :aria-label="tm('addRule')" color="primary" variant="tonal" rounded="pill"
          :disabled="disabled" @click="choose(-1)"><Plus :size="18" />{{ tm('create') }}</v-btn>
      </div>
      <p class="my-3">{{ tm('priority') }}</p>
      <button v-if="dirty && selected < 0" type="button" class="aw-select" aria-current="true" @click="choose(-1)">
        <strong>{{ tm('unsaved') }}</strong>
        <span>{{ draft?.platform_id }} · {{ draft?.session_id }}</span>
      </button>
      <p v-if="!assistant.rules.length">{{ tm('noRules') }}</p>
      <button v-for="(rule, i) in assistant.rules" type="button" :key="i"
        class="aw-select" :disabled="disabled" :aria-current="i === selected ? 'true' : undefined"
        @click="choose(i)">
        <strong>{{ rule.session_id === '*' ? tm('wildcard') : rule.session_id }}</strong>
        <span v-if="dirty && selected === i">{{ tm("unsaved") }}</span>
        <span>{{ rule.platform_id }} · {{ tm(rule.enabled ? 'ruleOn' : 'ruleOff') }}</span>
      </button>
    </section>
    <section v-if="draft" ref="editor" class="aw-panel aw-form" tabindex="-1">
      <v-btn class="aw-back" variant="text" rounded="pill" :disabled="disabled"
        @click="showEditor = false; $nextTick(() => list?.focus())">
        <ArrowLeft :size="18" class="mr-2" />{{ tm('tabs.rules') }}
      </v-btn>
      <div class="aw-line">
        <h2>{{ tm(selected < 0 ? 'addRule' : 'editRule') }}</h2>
        <v-switch v-model="draft.enabled" :disabled="disabled" hide-details color="primary" inset density="compact"
          :label="tm('useRule')" />
      </div>
      <p v-if="!assistant.enabled">{{ tm('pausedHint') }}</p>
      <p v-if="dirty" class="mt-1">{{ tm('saveBeforeLeaving') }}</p>
      <RecentSessions v-if="selected < 0 || draft.platform_id === 'aw_whatsapp'" :draft="draft"
        :rules="assistant.rules" :disabled="disabled" @choose="chooseSession" />
      <div class="aw-target">
        <p v-if="draft.session_id === '*'" class="aw-warning">{{ tm('wildcardScope') }}</p>
        <strong v-else-if="draft.session_id">{{ draft.platform_id }} · {{ draft.session_id }}</strong>
        <v-btn variant="text" rounded="pill" size="small" :disabled="disabled" @click="manual = !manual">
          {{ tm(manual ? 'hideManual' : 'manual') }}
        </v-btn>
      </div>
      <v-form :disabled="disabled" @submit.prevent>
        <div v-if="manual" class="aw-fields">
          <v-combobox v-model="draft.platform_id" :items="candidates" :label="tm('platform_id')"
            :return-object="false" hide-details variant="outlined" maxlength="512" />
          <v-text-field v-model.trim="draft.session_id" :label="tm('session_id')" maxlength="512"
            :placeholder="tm('sessionHint')" persistent-placeholder hide-details variant="outlined" />
        </div>
        <h3>{{ tm('trigger') }}</h3>
        <v-radio-group v-model="draft.mode" inline color="primary" hide-details>
          <v-radio v-for="mode in modes" :key="mode" :value="mode" :label="tm(`mode.${mode}`)" />
        </v-radio-group>
        <p>{{ tm(`explain.${draft.mode}`) }}</p>
        <div class="aw-fields">
          <v-combobox v-for="field in tags" :key="field" v-model="draft[field]" :label="tm(field)"
            :class="{ 'aw-wide': field === 'keywords' }" :delimiters="[',', '，']" multiple chips closable-chips
            hide-details variant="outlined" hide-no-data :return-object="false" :menu-icon="''" />
        </div>
        <p>{{ tm('tagHelp') }}</p>
        <h3 class="abilities">{{ tm('intelligence') }}</h3>
        <div class="aw-fields">
          <v-select v-for="key in sources" :key="key"
            v-model="draft[key]" :label="tm(key)" hide-details variant="outlined"
            :items="[{ value: '', title: tm('default') }, ...(key === 'provider_id' ? assistant.providers : assistant.personas)
              .map(id => ({ title: id, value: id }))]" />
          <v-select v-for="field in capabilities" :key="field" v-model="draft[field]" :label="tm(field)"
            :items="assistant[field]" :no-data-text="tm('noneAvailable')" multiple chips closable-chips
            variant="outlined" hide-details />
        </div>
        <p>{{ tm('capabilities') }}</p>
        <p v-if="draft.provider_id && !assistant.providers.includes(draft.provider_id)" class="text-error">
          {{ tm('providerMissing') }}
        </p>
        <p v-else-if="draft.drawing && draft.provider_id && !assistant.provider_details.some(p => p.id === draft?.provider_id && p.drawing)"
          class="text-error">{{ tm('drawingUnavailable') }}</p>
        <h3 class="instructions">{{ tm('feature.persona') }}</h3>
        <p>{{ tm('tuneHelp') }}</p>
        <v-textarea v-model="draft.instructions" :label="tm('instructions')" maxlength="12000" counter="12000"
          rows="4" auto-grow variant="outlined" class="mt-4" />
        <v-switch v-for="field in flags" :key="field" v-model="draft[field]" :label="tm(field)"
          density="comfortable" color="primary" inset hide-details />
        <div class="aw-fields">
          <v-text-field v-model.number="draft.context_limit" type="number" min="0" max="100"
            :label="tm('context')" variant="outlined" hide-details />
          <v-text-field v-model.number="draft.timeout_seconds" type="number" min="10" max="900"
            :label="tm('timeout')" variant="outlined" hide-details />
        </div>
      </v-form>
      <RuleTrial :key="selected" :private-chat="matched?.private" class="testing" :rule="draft" :disabled="disabled" :invalid="!!validation"
        :model-available="assistant.providers.includes(draft.provider_id)" @busy="emit('busy', $event)" />
      <div v-if="selected >= 0" class="aw-actions">
        <v-btn color="error" variant="text" rounded="pill" :disabled="disabled || dirty" @click="submit('clear')">
          {{ tm('clear') }}
        </v-btn>
        <v-btn color="error" variant="text" rounded="pill" :disabled="disabled" @click="submit('delete')">
          {{ tm('delete') }}
        </v-btn>
      </div>
      <div class="aw-save">
        <div v-if="error" role="alert" class="text-error">
          {{ error }}
          <v-btn v-if="conflict" variant="text" @click="reload">{{ tm('refresh') }}</v-btn>
        </div>
        <p v-else-if="dirty && validation" role="alert" class="text-error">{{ validation }}</p>
        <p v-else-if="!dirty && message" role="status" class="text-success">{{ message }}</p>
        <div class="aw-actions">
          <v-btn variant="text" rounded="pill" :disabled="disabled || !dirty" @click="select(selected)">
            {{ tm('reset') }}
          </v-btn>
          <v-btn color="primary" rounded="pill" variant="flat" :loading="saving"
            :disabled="disabled || !dirty || !!validation || conflict" @click="submit('save')">
            <Check :size="18" class="mr-2" />{{ tm('save') }}
          </v-btn>
        </div>
      </div>
    </section>
  </div>
</template>
