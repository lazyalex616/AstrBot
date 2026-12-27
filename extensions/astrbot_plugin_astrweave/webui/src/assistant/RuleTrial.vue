<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { FlaskConical } from '@lucide/vue';
import { tm } from '../i18n';
import { assistantApi, type Preview, type Rule, type Trial } from './api';

const props = defineProps<{ rule: Rule; invalid: boolean; disabled: boolean; modelAvailable: boolean; privateChat?: boolean }>();
const emit = defineEmits<{ busy: [value: boolean] }>();
const flags = ['private', 'mentioned', 'quoted'] as const;
const trial = reactive<Trial>({ text: '', sender_id: '', private: false, mentioned: false, quoted: false });
watch(() => props.privateChat, value => {
  trial.private = !!value;
  trial.mentioned = false;
  trial.quoted = false;
}, { immediate: true });
const preview = ref<Preview>();
const reply = ref('');
const error = ref('');
const running = ref('');
const ready = computed(() => !props.invalid && !!trial.text.trim() && !running.value && !props.disabled);
watch([trial, () => props.rule], () => {
  preview.value = undefined;
  reply.value = error.value = '';
}, { deep: true });

async function run(mode: 'preview' | 'test') {
  if (!ready.value || (mode === 'test' && !props.modelAvailable)) return;
  running.value = mode;
  emit('busy', true);
  error.value = reply.value = '';
  preview.value = undefined;
  try {
    if (mode === 'preview') {
      preview.value = await assistantApi.preview(props.rule, trial);
    } else {
      const result = await assistantApi.test(props.rule, trial.text);
      reply.value = result.text || tm('emptyReply');
    }
  } catch {
    error.value = tm(mode === 'preview' ? 'previewError' : 'testError');
  } finally {
    running.value = '';
    emit('busy', false);
  }
}
</script>

<template>
  <section class="aw-trial">
    <h3><FlaskConical :size="18" class="mr-1" />{{ tm('feature.testing') }}</h3>
    <p>{{ tm('trialScope') }}</p>
    <p v-if="!rule.enabled">{{ tm('offPreview') }}</p>
    <v-textarea v-model="trial.text" :disabled="disabled" :label="tm('trialText')" maxlength="12000"
      variant="outlined" rows="3" auto-grow class="mt-4" hide-details />
    <v-text-field v-model.trim="trial.sender_id" :disabled="disabled" :label="tm('sender')" maxlength="512"
      variant="outlined" class="mt-4" hide-details />
    <div class="aw-actions">
      <v-checkbox v-for="field in flags" :key="field" v-model="trial[field]" :disabled="disabled"
        :label="tm(field)" hide-details color="primary" density="comfortable" />
    </div>
    <p v-if="invalid">{{ tm('trialInvalid') }}</p>
    <p v-else-if="!modelAvailable">{{ tm('trialProvider') }}</p>
    <p v-else>{{ tm('trialModel') }}</p>
    <div class="aw-actions my-3">
      <v-btn variant="tonal" color="primary" rounded="pill" :disabled="!ready"
        :loading="running === 'preview'" @click="run('preview')">{{ tm('preview') }}</v-btn>
      <v-btn variant="outlined" color="primary" rounded="pill" :disabled="!ready || !modelAvailable"
        :loading="running === 'test'" @click="run('test')">{{ tm('test') }}</v-btn>
    </div>
    <p v-if="error" role="alert" class="text-error">{{ error }}</p>
    <div v-if="preview || reply" class="aw-result" role="status">
      <template v-if="preview">{{ tm('reason.' + preview.reason) }}</template>
      <template v-else>{{ reply }}</template>
    </div>
  </section>
</template>
