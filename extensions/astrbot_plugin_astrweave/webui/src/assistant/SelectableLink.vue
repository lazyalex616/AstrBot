<script setup lang="ts">
import { ref } from 'vue';
import { Copy } from '@lucide/vue';
import { tm } from '../i18n';

const props = defineProps<{ url: string; label: string; button: string }>();
const field = ref<HTMLInputElement>();
const result = ref('');

async function copy() {
  // Clipboard access can be denied to sandboxed plugin views.
  field.value?.select();
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(props.url);
    else if (!document.execCommand('copy')) throw new Error('Clipboard unavailable');
    result.value = 'copied';
  } catch {
    field.value?.select();
    result.value = 'manualCopy';
  }
}
</script>

<template>
  <div class="aw-url">
    <label>
      {{ label }}
      <input ref="field" :value="url" readonly autocomplete="off" @focus="field?.select()" />
    </label>
    <v-btn variant="tonal" rounded="pill" color="primary" @click="copy">
      <Copy :size="17" class="mr-2" />{{ button }}
    </v-btn>
    <p v-if="result" role="status">{{ tm(result) }}</p>
  </div>
</template>
