import { svelte } from '@sveltejs/vite-plugin-svelte'

export default {
  plugins: [svelte()],
  build: { license: { fileName: 'THIRD_PARTY_LICENSES.md' } },
}
