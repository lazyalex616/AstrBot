import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';
import vuetify from 'vite-plugin-vuetify';

export default defineConfig({
  base: './',
  // Compile shared dashboard utilities against the plugin build, without a second node_modules tree.
  esbuild: { tsconfigRaw: '{"compilerOptions":{"target":"ES2022"}}' },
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
