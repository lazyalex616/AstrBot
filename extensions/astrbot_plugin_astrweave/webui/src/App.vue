<script setup lang="ts">
import { provide, ref } from 'vue';
import { tm } from './i18n';

const prompt = ref('');
let resolve: ((value: boolean) => void) | undefined;
provide('$confirm', ({message}: {message: string}) => new Promise<boolean>(finish => {
  if (resolve) return finish(false);
  prompt.value = message;
  resolve = finish;
}));
function close(value = false) {
  prompt.value = '';
  resolve?.(value);
  resolve = undefined;
}
</script>

<template>
  <v-app>
    <RouterView />
    <v-dialog :model-value="!!prompt" max-width="420" @update:model-value="close(false)">
      <v-card>
        <v-card-title>{{ tm('confirm') }}</v-card-title>
        <v-card-text>{{ prompt }}</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn rounded="pill" @click="close(false)">{{ tm('cancel') }}</v-btn>
          <v-btn rounded="pill" color="primary" variant="tonal" @click="close(true)">{{ tm('confirm') }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </v-app>
</template>
