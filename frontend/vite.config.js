import process from 'node:process'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig(({ command }) => {
  if (command === 'build' && process.env.VERCEL && !process.env.VITE_API_URL?.trim()) {
    throw new Error('Set VITE_API_URL in Vercel to the deployed FastAPI base URL.');
  }

  return {
    plugins: [react()],
  };
})
