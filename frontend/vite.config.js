import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/activities': 'http://localhost:8000',
      '/planning': 'http://localhost:8000',
      '/users': 'http://localhost:8000',
      '/auth': 'http://localhost:8000',
    }
  }
})
