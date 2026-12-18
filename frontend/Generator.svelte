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
    replay: string | null
    verified_position: boolean
    changed: boolean | null
  }
</script>

<script lang="ts">
  import { onMount } from 'svelte'

  type Field = { key: string, kind: 'text' | 'integer' | 'number' | 'boolean', value: string }
  type Workflow = { path: string, revision: string, batch_size: string | null, batch_key: string | null, fields: Field[] }
  let { onPending, onSaved, replaying }: { replaying: boolean, onPending: (count: number) => void, onSaved: (items: GalleryImage[]) => void } = $props()
  let paths = $state<string[]>([])
  let workflow = $state<Workflow>()
  let selected = $state('')
  let pending = $state('')
  let error = $state('')
  let saved = $state('')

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
    saved = ''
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
    if (!workflow || pending || replaying) return
    error = ''
    saved = ''
    const {path, revision, fields} = workflow
    const values = Object.fromEntries(fields.map(field => [field.key, field.value]))
    const size = Number(workflow.batch_key === null ? workflow.batch_size : values[workflow.batch_key])
    const count = Number.isInteger(size) && size > 0 && size <= 32 ? size : 1
    pending = count === 1 ? 'Generating…' : `Generating ${count} images…`
    onPending(count)
    try {
      const results = await request<GalleryImage[]>('/api/generate', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Steersman': 'generate'},
        body: JSON.stringify({path, revision, values})
      })
      onSaved(results)
      saved = results.length === 1 ? 'Saved 1 image' : `Saved ${results.length} images`
    } catch {
      error ||= 'Connection lost. Check ComfyUI history and reload the gallery for saved results before submitting again.'
    } finally {
      onPending(0)
      pending = ''
    }
  }
</script>

<h2>Generator</h2>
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
    <button class="run" disabled={replaying} onclick={generate}>Generate</button>
  {:else if !paths.length && !pending && !error}
    <p>No workflows found. Save one in ComfyUI and refresh.</p>
  {/if}
</fieldset>
<div role="status">{pending || saved}</div>
{#if error}<p role="alert">{error}</p>{/if}

<style>
  h2 { margin: 0 0 1.25rem; font-size: 1.1rem }
  [role=status], p { color: #bbc0ca; font-size: .85rem }
  button:disabled { cursor: wait; opacity: .65 }
  fieldset { min-width: 0; border: 0; padding: 0; margin: 0 }
  label { color: #c8d1da; font-size: .86rem; display: grid; gap: .35rem; min-width: 0 }
  .picker { display: grid; grid-template-columns: minmax(0,1fr) auto; align-items: end; gap: .5rem }
  fieldset > * { margin-bottom: 1rem }
  input, textarea, select { min-width: 0; width: 100%; box-sizing: border-box; font: inherit; font-size: .95rem; color: inherit; background: #191c20; border: 1px solid #555e67; padding: .6rem; border-radius: .4rem }
  textarea { resize: vertical }
  .run { background: #93dbcc; color: #141619; font-weight: 600; width: 100% }
  .run:hover:enabled { background: #a7efdf }
  [role=alert] { color: #ffcf89 }
</style>
