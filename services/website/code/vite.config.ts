import path from 'node:path'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'
import { formRequestProxy } from './vite-plugin-forms.js'

export default defineConfig({
  plugins: [react(), tailwindcss(), formRequestProxy()],
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
    },
  },
})
