<script module lang="ts">
  export type GalleryImage = {
    kind: "text" | "media"
    dependencies: string[]
    source: string
    revision: string
    name: string
    original: string | null
    preview: string | null
    batch_id: string
    batch_position: string
    batch_size: string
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

  type Field = { key: string, kind: 'media' | 'text' | 'integer' | 'seed' | 'number' | 'boolean', value: string, random?: boolean, picker?: HTMLInputElement, item?: GalleryImage }
  type Preset = { key: string, fields: string[], options: string[][] }
  type Workflow = { sources: Record<string, {path: string, sha256: string}>, matched: string | null, path: string, revision: string, batch_size: string | null, batch_key: string | null, fields: Field[], presets: Preset[] }
  let { images, busy = $bindable(), onPending, onSaved, replaying }: { images: GalleryImage[], busy: boolean, replaying: boolean, onPending: (count: number) => void, onSaved: (items: GalleryImage[]) => void } = $props()
  let paths = $state<string[]>([])
  let workflow = $state<Workflow>()
  let selected = $state('')
  let pending = $state('')
  let error = $state('')
  let loadingError = $state(false)
  let saved = $state('')

  let copied = $state('')
  const deleted = $derived(!!copied && !images.some(item => item.source === workflow?.path))

  let name = $state('')
  let unmatched = $derived(!!copied && selected === workflow?.path)

  function selectSaved(path: string) {
    if (!paths.includes(path)) paths = [...paths, path].sort()
    selected = path
  }
  let heading: HTMLHeadingElement
  $effect(() => { busy = !!pending })

  export function copyFrom(item: GalleryImage) {
    heading.focus()
    heading.scrollIntoView()
    void load(item.source, item.name)
  }

  let choices = $state<{path: string, key: string}[]>([])
  let using = $state<GalleryImage>()
  let text = ''
  let skipped = $state(0)

  export async function useInput(item: GalleryImage) {
    if (!item.original || pending) return
    heading.focus()
    heading.scrollIntoView()
    pending = 'Finding compatible workflows…'
    using = item
    error = saved = ''
    loadingError = true
    choices = []
    skipped = 0
    try {
      if (item.kind === 'text') {
        const response = await fetch(item.original)
        if (!response.ok) throw new Error()
        text = new TextDecoder('utf-8', {ignoreBOM: true}).decode(await response.arrayBuffer())
      }
      const fields = await request<Record<string, string[] | null>>('/api/compatible?kind=' + item.kind)
      paths = Object.keys(fields)
      for (const [path, keys] of Object.entries(fields)) {
        if (!keys) skipped++
        else for (const key of keys) choices.push({path, key})
      }
    } catch {
      error ||= 'Could not load source or workflows. Refresh and try again.'
      using = undefined
    } finally {
      pending = ''
    }
  }

  async function choose(path: string, key: string, item: GalleryImage) {
    if (!workflow || selected !== path) await load(path)
    const field = workflow?.fields.find(f => f.key === key && f.kind === item.kind)
    if (!field) {
      error ||= 'Workflow changed. Choose the input again.'
      return
    }
    if (field.picker) field.picker.value = ''
    field.item = item
    if (item.kind === 'text') field.value = text
    using = undefined
    choices = []
  }

  function presetFields(preset: Preset): Field[] {
    return preset.fields.map(key => workflow!.fields.find(field => field.key === key)!)
  }

  async function request<T>(url: string, options?: RequestInit): Promise<T> {
    const response = await fetch(url, {cache: 'no-store', redirect: 'error', ...options})
    const data = await response.json()
    if (!response.ok) {
      if (typeof data.detail === 'string') error = data.detail
      throw new Error()
    }
    return data
  }

  async function load(path = '', source = '') {
    if (pending) return
    using = undefined
    if (!source) {
      selected = path
      copied = ''
      workflow = undefined
    }
    error = ''
    saved = ''
    loadingError = true
    pending = path ? 'Loading saved settings…' : 'Connecting to ComfyUI…'
    try {
      if (path) {
        workflow = await request<Workflow>('/api/form?path=' + encodeURIComponent(path))
        // Saved workflows explore new seeds. Copies reproduce the recorded one.
        for (const field of workflow.fields) if (field.kind === 'seed') field.random = !source
        if (workflow.matched) selectSaved(workflow.matched)
        else selected = path
        copied = source
        name = ''
      } else {
        paths = []
        paths = await request<string[]>('/api/workflows')
      }
    } catch {
      error ||= 'Couldn’t load workflows. Check Steersman and ComfyUI, then refresh.'
      if (source) error = "Couldn’t copy " + source + ". " + error
    } finally {
      pending = ''
    }
  }
  onMount(() => { void load() })

  function post<T>(action: 'generate' | 'save', {path, revision, fields}: Workflow, values: Record<string, string>, uploads?: Record<string, string>) {
    const project_inputs = Object.fromEntries(fields.filter(f => f.item).map(f => [f.key, f.item!.source]))
    return request<T>('/api/' + action, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Steersman': action},
      body: JSON.stringify({path, revision, values, uploads, project_inputs, name: action === 'save' ? name : undefined})
    })
  }

  async function run(action: 'generate' | 'save') {
    if (!workflow || pending || replaying || deleted) return
    error = ''
    saved = ''
    loadingError = false
    const values = () => Object.fromEntries(workflow!.fields.map(field => [field.key, field.value]))
    if (action === 'save') {
      pending = 'Saving workflow…'
      try {
        const path = await post<string>(action, workflow, values())
        selectSaved(path)
        saved = 'Saved ' + path + ' to ComfyUI'
      } catch {
        error ||= 'Check ComfyUI workflows before retrying the save.'
      } finally {
        pending = ''
      }
      return
    }
    const uploads = new Map<string, string>()
    pending = 'Reading source images…'
    try {
      for (const field of workflow.fields) {
        if (field.item || field.kind !== 'media') continue
        const file = field.picker?.files?.[0]
        if (!file) {
          error = 'Choose a local image for ' + field.key
          return
        }
        const bytes = await file.arrayBuffer()
        const expected = workflow.sources[field.key]?.sha256
        if (expected) {
          const digest = await crypto.subtle.digest('SHA-256', bytes)
          const actual = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
          if (actual !== expected && !confirm('Source image differs from the recorded file for ' + field.key + '. Upload this image and generate?')) return
        }
        const reader = new FileReader()
        const url = await new Promise<string>((resolve, reject) => {
          reader.onload = () => resolve(String(reader.result))
          reader.onerror = reject
          reader.readAsDataURL(new Blob([bytes]))
        })
        uploads.set(field.key, url.split(',')[1])
      }
    } catch {
      error = 'Couldn’t read source images. Choose the files again.'
      return
    } finally {
      pending = ''
    }
    // Below 2³¹, which fits seed widgets with signed or unsigned 32-bit limits.
    for (const field of workflow.fields) if (field.random) field.value = String(crypto.getRandomValues(new Uint32Array(1))[0] >>> 1)
    const submitted = values()
    const size = Number(workflow.batch_key === null ? workflow.batch_size : submitted[workflow.batch_key])
    const count = Number.isInteger(size) && size > 0 && size <= 32 ? size : 1
    pending = count === 1 ? 'Generating…' : `Generating ${count} items…`
    onPending(count)
    try {
      const results = await post<GalleryImage[]>(action, workflow, submitted, Object.fromEntries(uploads))
      onSaved(results)
      saved = results.length === 1 ? 'Saved 1 item' : `Saved ${results.length} items`
    } catch {
      error ||= 'Connection lost. Check ComfyUI history and reload the gallery for saved results before submitting again.'
    } finally {
      onPending(0)
      pending = ''
    }
  }
</script>

<h2 bind:this={heading} tabindex="-1">Generator</h2>
{#if error && loadingError}<p role="alert">{error}</p>{/if}
<fieldset disabled={!!pending}>
  {#if using}
    {@const item = using}
    <strong>Use {item.name} as input</strong>
    {#each choices as {path, key}}
      <button class="choice" onclick={() => choose(path, key, item)}>{path} → {key}</button>
    {/each}
    {#if !pending && !choices.length}<p>No compatible workflow fields found.</p>{/if}
    {#if skipped}<p>Couldn’t load {skipped} workflows. Check their forms and installed nodes.</p>{/if}
    <button onclick={() => using = undefined}>Cancel</button>
  {/if}
  <div hidden={!!using} class="controls">
  <div class="picker">
    <label>Workflow
      <select value={selected} onchange={event => load(event.currentTarget.value)}>
        <option value="" disabled>Choose a saved workflow</option>
        {#if unmatched}<option value={selected} disabled>Copied from gallery</option>{/if}
        {#each paths as path}<option value={path}>{path}</option>{/each}
      </select>
    </label>
    <button onclick={() => load()}>Refresh</button>
  </div>
  {#if workflow}
    {#if deleted}
      <p role="alert">The copied output is in Trash. Undo to use these edits, or Refresh to discard them.</p>
    {:else if copied}
      <p>Copied from {copied}. Generate creates a new batch.</p>
    {/if}
    {#each workflow.fields as field, i (field)}
      {@const preset = workflow.presets.find(p => p.fields.includes(field.key))}
      {#if preset}
        {#if preset.fields[0] === field.key}
          {@const members = presetFields(preset)}
          {@const current = members.map(f => f.value)}
          {@const chosen = preset.options.findIndex(option => option.every((value, j) => value === current[j]))}
          <label>{preset.key}
            <select value={String(chosen)} onchange={event => {
              const option = preset.options[Number(event.currentTarget.value)]
              if (option) members.forEach((f, j) => f.value = option[j])
            }}>
              {#if chosen < 0}<option value="-1">{current.join(' × ')} (current)</option>{/if}
              {#each preset.options as option, j}<option value={String(j)}>{option.join(' × ')}</option>{/each}
            </select>
          </label>
        {/if}
      {:else if field.kind === 'seed'}
      <div class="seed">
        <div class="head">
          <label for="seed-{i}">{field.key}</label>
          <label class="random"><input type="checkbox" aria-label={'Random ' + field.key} bind:checked={field.random} /> Random</label>
        </div>
        <input id="seed-{i}" type="text" inputmode="numeric" readonly={field.random} aria-describedby={field.random ? `seed-${i}-hint` : undefined} bind:value={field.value} />
        {#if field.random}<small id="seed-{i}-hint">Each Generate picks a new seed and shows it here.</small>{/if}
      </div>
      {:else}
      <label>{field.key}
        {#if field.item}<small>From {field.item.name}</small>{/if}
        {#if field.kind === 'media'}
          {#if workflow.sources[field.key]?.path}
            <small>Recorded source path<br />{workflow.sources[field.key].path}</small>
          {/if}
          <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" bind:this={field.picker} onchange={() => field.item = undefined} />
          <small>{field.item ? 'Choose a file to replace the project input.' : 'Generate uploads this image to ComfyUI and saves a copy with the batch.'}</small>
        {:else if field.kind === 'boolean'}
          <select bind:value={field.value}>
            <option value="true">True</option>
            <option value="false">False</option>
          </select>
        {:else if field.kind === 'text'}
          {#if field.item}<small>Editing creates independent text.</small>{/if}
          <textarea oninput={() => field.item = undefined} rows="3" bind:value={field.value}></textarea>
        {:else}
          <input type="text" inputmode={field.kind === 'integer' ? 'numeric' : 'decimal'} bind:value={field.value} />
        {/if}
      </label>
      {/if}
    {:else}
      <p>This workflow uses its saved settings.</p>
    {/each}
    <button class="run" disabled={replaying || deleted} onclick={() => run('generate')}>Generate</button>
    {#if unmatched}
      <label>New workflow name (without .json)
        <input type="text" maxlength="80" bind:value={name} />
      </label>
      {#if workflow.fields.some(field => field.kind === 'media')}
        <p>Save keeps the recorded ComfyUI image names. Only Generate uploads selected files.</p>
      {/if}
      <button disabled={!name || replaying || deleted} onclick={() => run('save')}>Save to ComfyUI</button>
    {/if}
  {:else if !paths.length && !pending && !error}
    <p>No workflows found. Save one in ComfyUI and refresh.</p>
  {/if}
  </div>
</fieldset>
{#if error && !loadingError}<p role="alert">{error}</p>{/if}
<div role="status">{pending || saved}</div>

<style>
  h2 { margin: 0 0 1.25rem; font-size: 1.1rem }
  [role=status], p { overflow-wrap: anywhere; color: #bbc0ca; font-size: .85rem }
  button:disabled { cursor: wait; opacity: .65 }
  .choice { display: block; width: 100%; overflow-wrap: anywhere; text-align: left }
  fieldset { min-width: 0; border: 0; padding: 0; margin: 0 }
  label, .seed { color: #c8d1da; font-size: .86rem; display: grid; gap: .35rem; min-width: 0 }
  .picker { display: grid; grid-template-columns: minmax(0,1fr) auto; align-items: end; gap: .5rem }
  fieldset > *, .controls > * { margin-bottom: 1rem }
  input, textarea, select { min-width: 0; width: 100%; box-sizing: border-box; font: inherit; font-size: .95rem; color: inherit; background: #191c20; border: 1px solid #555e67; padding: .6rem; border-radius: .4rem }
  small { overflow-wrap: anywhere }
  textarea { resize: vertical }
  .head { display: flex; justify-content: space-between; align-items: center; gap: .5rem }
  .random { display: flex; align-items: center; gap: .35rem; white-space: nowrap; flex: none }
  .random input { width: auto }
  input[readonly] { color: #9aa3ad }
  .run { background: #93dbcc; color: #141619; font-weight: 600; width: 100% }
  .run:hover:enabled { background: #a7efdf }
  [role=alert] { color: #ffcf89 }
</style>
