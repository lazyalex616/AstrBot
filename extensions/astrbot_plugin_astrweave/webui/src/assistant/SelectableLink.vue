<script setup lang="ts">
import { ref } from 'vue';
import { Copy } from '@lucide/vue';
import { tm } from '../i18n';
import { copyToClipboard } from '../../../../../dashboard/src/utils/clipboard';

const props = defineProps<{ url: string; label: string; button: string }>();
const field = ref<HTMLInputElement>();
const result = ref('');

async function copy() {
  const copied = await copyToClipboard(props.url);
  if (!copied) field.value?.select();
  result.value = copied ? 'copied' : 'manualCopy';
}
</script>

<template>
  <div class="aw-url">
    <label>
      {{ label }}
      <input ref="field" :value="url" readonly autocomplete="off" @focus="field?.select()" />
    </label>
    <v-btn variant="tonal" color="primary" @click="copy">
      <Copy :size="17" class="mr-2" />{{ button }}
    </v-btn>
    <p v-if="result" role="status">{{ tm(result) }}</p>
  </div>
</template>
