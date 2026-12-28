import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const { version } = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')) as { version: string }

export default defineConfig({
  plugins: [react()],
  base: '/',
  define: { __EOS_VERSION__: JSON.stringify(version) },
  build: {
    outDir: '../src/argus/admin_web',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2022',
  },
  preview: {
    // What the server sends in production, so the browser tests meet the same limits.
    headers: {
      'Content-Security-Policy': "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; font-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; manifest-src 'self'",
    },
  },
})
