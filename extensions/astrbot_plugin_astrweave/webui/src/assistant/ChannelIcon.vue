<script setup lang="ts">
import { Aperture, MessagesSquare, Phone, Sparkles } from '@lucide/vue';
import type { Channel } from './api';

defineProps<{ kind: Channel }>();
const icons = { wechat: MessagesSquare, whatsapp: Phone, chatgpt: Aperture, gemini: Sparkles };
</script>

<template>
  <span class="aw-icon" :class="'aw-' + kind"><component :is="icons[kind]" :size="19" /></span>
</template>
