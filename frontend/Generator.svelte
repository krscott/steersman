<script module lang="ts">
  export type GalleryImage = {
    name: string
    original: string | null
    preview: string | null
    batch: string
    seed: string | null
    inputs: string
    models: string[]
    tags: string[]
    favorite: boolean
  }
</script>

<script lang="ts">
  import { onMount } from 'svelte'
  import Picture from './Picture.svelte'

  type Field = { key: string, kind: 'text' | 'integer' | 'number' | 'boolean', value: string }
  type Workflow = { path: string, revision: string, fields: Field[] }
  let { onSaved }: { onSaved: (items: GalleryImage[]) => void } = $props()
  let paths = $state<string[]>([])
  let workflow = $state<Workflow>()
  let selected = $state('')
  let pending = $state('')
  let error = $state('')
  let results = $state<GalleryImage[]>([])

  async function request<T>(url: string, options?: RequestInit): Promise<T> {
    const response = await fetch(url, {cache: 'no-store', redirect: 'error', ...options})
    const data = await response.json()
    if (!response.ok) {
      if (typeof data.detail === 'string') error = data.detail
      throw new Error()
    }
    return data
  }

  async function load(path = '') {
    if (pending) return
    selected = path
    workflow = undefined
    error = ''
    results = []
    pending = path ? 'Loading saved settings…' : 'Connecting to ComfyUI…'
    try {
      if (path) {
        workflow = await request<Workflow>('/api/form?path=' + encodeURIComponent(path))
      } else {
        paths = []
        paths = await request<string[]>('/api/workflows')
      }
    } catch {
      error ||= 'Couldn’t load workflows. Check Steersman and ComfyUI, then refresh.'
    } finally {
      pending = ''
    }
  }
  onMount(() => { void load() })

  async function generate() {
    if (!workflow || pending) return
    pending = 'Generating… Waiting for ComfyUI and saving outputs.'
    error = ''
    results = []
    const {path, revision, fields} = workflow
    const values = Object.fromEntries(fields.map(field => [field.key, field.value]))
    try {
      results = await request<GalleryImage[]>('/api/generate', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Steersman': 'generate'},
        body: JSON.stringify({path, revision, values})
      })
      onSaved(results)
    } catch {
      error ||= 'Connection lost. Check ComfyUI history and reload the gallery for saved results before submitting again.'
    } finally {
      pending = ''
    }
  }
</script>

<div class="layout">
  <fieldset disabled={!!pending}>
    <div class="picker">
      <label>Workflow
        <select value={selected} onchange={event => load(event.currentTarget.value)}>
          <option value="" disabled>Choose a saved workflow</option>
          {#each paths as path}<option value={path}>{path}</option>{/each}
        </select>
      </label>
      <button onclick={() => load()}>Refresh</button>
    </div>
    {#if workflow}
      {#each workflow.fields as field}
        <label>{field.key}
          {#if field.kind === 'boolean'}
            <select bind:value={field.value}>
              <option value="true">True</option>
              <option value="false">False</option>
            </select>
          {:else if field.kind === 'text'}
            <textarea rows="3" bind:value={field.value}></textarea>
          {:else}
            <input type="text" inputmode={field.kind === 'integer' ? 'numeric' : 'decimal'} bind:value={field.value} />
          {/if}
        </label>
      {:else}
        <p>This workflow uses its saved settings.</p>
      {/each}
      <button class="run" onclick={generate}>Generate</button>
    {:else if !paths.length && !pending && !error}
      <p>No workflows found. Save one in ComfyUI and refresh.</p>
    {/if}
  </fieldset>
  <div>
    <div role="status">{pending || (results.length ? 'Saved to gallery' : '')}</div>
    {#if error}<p role="alert">{error}</p>{/if}
    {#each results as item}
      <Picture {...item} />
      <p>{item.name}</p>
    {/each}
  </div>
</div>

<style>
  .layout { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,22rem),1fr)); gap: 2rem; margin-top: 1.5rem }
  fieldset { min-width: 0; border: 0; padding: 0; margin: 0 }
  label { display: grid; gap: .35rem; min-width: 0 }
  .picker { display: grid; grid-template-columns: 1fr auto; align-items: end; gap: .5rem }
  fieldset > * { margin-bottom: 1rem }
  input, textarea, select { min-width: 0; font: inherit; color: inherit; background: #191c20; border: 1px solid #555e67; padding: .6rem; border-radius: .4rem }
  textarea { resize: vertical }
  .run { background: #93dbcc; color: #141619; font-weight: 600; width: 100% }
  .run:hover { background: #a7efdf }
  [role=alert] { color: #ffcf89 }
</style>
