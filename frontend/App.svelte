<script lang="ts">
  import Generator from './Generator.svelte'
  import Picture from './Picture.svelte'

  type Item = {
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

  async function load(): Promise<{name: string, images: Item[]}> {
    const response = await fetch('/api/project', {cache: 'no-store'})
    if (!response.ok) throw new Error(response.statusText)
    return response.json()
  }

  let project = $state(load())
  let generator = $state(false)
  let visited = $state(false)
  let viewer = $state<HTMLDialogElement>()
  let index = $state(0)
  let open = $state(false)
  let count = $state(0)

  function select(next: number) {
    if (next < 0 || next >= count) return
    index = next
    viewer?.scrollTo(0, 0)
  }

  function show(i: number, length: number) {
    count = length
    open = true
    viewer?.showModal()
    select(i)
  }

  function navigate(event: KeyboardEvent) {
    if (!viewer?.open) return
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    if (event.key === 'ArrowLeft') select(index - 1)
    if (event.key === 'ArrowRight') select(index + 1)
  }
</script>

<svelte:window onkeydown={navigate} />
<header>Steersman</header>
<nav aria-label="Views">
  <button aria-pressed={!generator} onclick={() => generator = false}>Gallery</button>
  <button aria-pressed={generator} onclick={() => { visited = true; generator = true }}>Generator</button>
</nav>
<div hidden={!generator}>
  {#if visited}<Generator refreshGallery={() => project = load()} />{/if}
</div>
<div hidden={generator}>
{#await project}
  <p>Opening project…</p>
{:then {name, images}}
  <h1>{name}</h1>
  {#if images.length}
    <p>{images.length} {images.length === 1 ? 'image' : 'images'}</p>
    <div class="grid">
      {#each images as item, i}
        <button class="tile" onclick={() => show(i, images.length)}>
          <Picture {...item} />
          <strong>{item.name}</strong>
          {#if !item.original}<span>Original missing</span>{/if}
        </button>
      {/each}
    </div>
    <dialog onclose={(event) => open = event.currentTarget.open} bind:this={viewer} aria-label="Image viewer">
      <nav>
        <button aria-disabled={index === 0} onclick={() => select(index - 1)}>← Previous</button>
        <small aria-live="polite">{index + 1} / {images.length}</small>
        <button aria-disabled={index === images.length - 1} onclick={() => select(index + 1)}>Next →</button>
        <button onclick={() => viewer?.close()}>Close</button>
      </nav>
      {#if open}{#key index}
        {@const item = images[index]}
        <div class="detail">
          <Picture {...item} full />
          <section>
            <h2>{item.name}</h2>
            {#if !item.original}<span>Original missing</span>{/if}
            <dl>
              <dt>Batch</dt><dd>{item.batch}</dd>
              {#if item.seed !== null}<dt>Seed</dt><dd>{item.seed}</dd>{/if}
              <dt>Models</dt><dd>{item.models.join(', ') || 'None'}</dd>
              <dt>Tags</dt><dd>{item.tags.join(', ') || 'None'}</dd>
              <dt>Favorite</dt><dd>{item.favorite ? 'Yes' : 'No'}</dd>
              <dt>Resolved inputs</dt><dd><code>{item.inputs}</code></dd>
            </dl>
          </section>
        </div>
      {/key}{/if}
    </dialog>
  {:else}
    <h2>No tracked images</h2>
    <p>Open a project with Steersman companion files for PNG, JPEG, GIF or WebP images.</p>
  {/if}
{:catch}
  <p role="alert">Couldn’t load the project. Check that Steersman is running and reload.</p>
{/await}
</div>

<style>
  :global(body) {
    color-scheme: dark;
    background: #141619;
    color: #f0f2f4;
    font: 1rem/1.5 system-ui, sans-serif;
    margin: clamp(1rem, 4vw, 4rem);
    overflow-wrap: anywhere;
  }
  header, dt { color: #93dbcc; font-size: .8rem; letter-spacing: .08em; text-transform: uppercase }
  h1, h2, p { margin: .5rem 0 }
  p { color: #bbc0ca }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 14rem), 1fr)); gap: 1rem; margin-top: 2rem }
  button[aria-pressed=true] { color: #93dbcc; box-shadow: inset 0 -2px }
  :global(button) { color: inherit; font: inherit; background: #24282e; border: none; border-radius: .5rem; padding: .65rem; cursor: pointer }
  button:hover:not([aria-disabled=true]) { background: #353c45 }
  button:focus-visible { outline: 3px solid #93dbcc }
  button[aria-disabled=true] { color: #929aa5; cursor: default }
  .tile { text-align: left; display: flex; flex-direction: column; gap: .5rem }
  span { color: #ffcf89; font-size: .9rem }
  dialog { color: inherit; background: #191c20; border: none; padding: 0; width: 96vw; max-width: 96vw; max-height: 96dvh; border-radius: .75rem }
  dialog::backdrop { background: #000c }
  nav { display: flex; gap: .5rem; margin: 1rem 0 }
  dialog nav { margin: 0; display: flex; gap: .5rem; align-items: center; padding: .75rem; position: sticky; z-index: 1; top: 0; background: inherit; flex-wrap: wrap }
  dialog nav button:last-child { margin-left: auto }
  .detail { display: grid; grid-template-columns: minmax(0, 1fr) minmax(16rem, 26%); height: 80dvh }
  section { padding: 0 1rem; overflow: auto }
  h2 { font-size: 1.15rem }
  dd { margin: .2rem 0 1rem }
  code { white-space: pre-wrap }
  @media (max-width: 48rem) {
    .detail { grid-template-columns: 100%; grid-template-rows: 48dvh auto; height: auto }
    dialog nav { font-size: .85rem; gap: .25rem; padding: .4rem }
    nav button { padding: .7rem .4rem }
  }
</style>
