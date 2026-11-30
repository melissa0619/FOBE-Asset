
import { defineConfig } from 'vite';
import { resolve } from 'node:path';

const gatewayTarget = process.env.FOBE_NODE_RED_TARGET || 'http://127.0.0.1:1880';
const repositoryRoot = import.meta.dirname;

export default defineConfig({
  base: '/AssetManagement/',
  root: resolve(repositoryRoot, 'frontend'),
  envDir: repositoryRoot,
  publicDir: resolve(repositoryRoot, 'public'),

  build: {
    outDir: resolve(repositoryRoot, '.frontend-build'),
    emptyOutDir: true,
    copyPublicDir: false,
    rollupOptions: {
      input: {
        modelView: resolve(repositoryRoot, 'frontend', 'index.html'),
        mapping: resolve(repositoryRoot, 'frontend', 'asset-mapping.html')
      },
      output: {
        entryFileNames: 'assets/[name]-[hash].js',
        chunkFileNames: 'assets/[name]-[hash].js',
        assetFileNames: 'assets/[name]-[hash][extname]'
      }
    }
  },

  server: {
    proxy: {
      '/api': {
        target: gatewayTarget,
        changeOrigin: true
      }
    }
  }
});
