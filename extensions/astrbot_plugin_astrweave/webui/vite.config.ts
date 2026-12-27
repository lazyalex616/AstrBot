import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';
import vuetify from 'vite-plugin-vuetify';

export default defineConfig({
  base: './',
  plugins: [vue(), vuetify({ autoImport: true })],
  build: {
    outDir: '../views/assistant',
    emptyOutDir: false,
    rollupOptions: {
      output: {
        entryFileNames: 'assistant.js',
        assetFileNames: '[name][extname]',
      },
    },
  },
});
