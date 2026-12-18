<script lang="ts">
  import Generator, { type GalleryImage } from './Generator.svelte'
  import Picture from './Picture.svelte'

  let images = $state<GalleryImage[]>([])
  async function load(): Promise<string> {
    const response = await fetch('/api/project', {cache: 'no-store'})
    if (!response.ok) throw new Error(response.statusText)
    const data = await response.json()
    images = data.images
    return data.name
  }

  const project = load()
  let generator = $state<ReturnType<typeof Generator>>()
  let busy = $state(false)
  let pending = $state(0)
  let viewer = $state<HTMLDialogElement>()
  let index = $state(0)
  let open = $state(false)

  let replaying = $state<GalleryImage>()
  let failure = $state<{item: GalleryImage, message: string}>()

  const badges = {
    missing: { label: 'Original missing', path: 'M3 3l18 18M8 3h11a2 2 0 0 1 2 2v11M3 8v11a2 2 0 0 0 2 2h11M3 17l5-5 4 4' },
    replaying: { label: 'Replaying…', path: 'M3 10a9 9 0 1 1 1 7M3 4v6h6' },
    failed: { label: 'Replay failed', path: 'M12 3 2 21h20ZM12 10v4m0 3v.1' },
    changed: { label: 'Restored file differs', path: 'M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18ZM12 11v5m0-9v.1' }
  }

  function tileStatus(item: GalleryImage) {
    if (replaying === item) return badges.replaying
    if (failure?.item === item) return badges.failed
    if (!item.original) return badges.missing
    return item.changed ? badges.changed : null
  }

  async function replay(item: GalleryImage) {
    if (pending || replaying || !item.replay) return
    failure = undefined
    replaying = item
    try {
      const response = await fetch(item.replay, {
        method: 'POST', redirect: 'error', headers: {'X-Steersman': 'replay'}
      })
      const result = await response.json()
      if (response.ok) Object.assign(item, result)
      else failure = {item, message: result.detail}
    } catch {
      failure = {item, message: 'Connection lost. Check ComfyUI history and reload the gallery before replaying again.'}
    } finally {
      replaying = undefined
    }
  }

  function prepend(items: GalleryImage[]) {
    if (open) index += items.length
    images = [...items, ...images]
  }

  function select(next: number) {
    if (next < 0 || next >= images.length) return
    index = next
    viewer?.scrollTo(0, 0)
  }

  function show(i: number) {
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
{#await project}
  <p>Opening project…</p>
{:then name}
<div class="studio">
  <aside>
    <Generator bind:this={generator} bind:busy replaying={!!replaying} onPending={count => pending = count} onSaved={prepend} />
  </aside>
  <div class="gallery">
    <div class="heading">
      <h1>{name}</h1>
      <p>{images.length} {images.length === 1 ? 'image' : 'images'}</p>
    </div>
  {#if images.length || pending}
    <div class="grid">
      {#each Array(pending) as _, i}
        <div class="tile placeholder" aria-hidden="true">
          <div class="loading"><div class="spinner"></div></div>
          {pending === 1 ? 'Generating…' : `Image ${i + 1} of ${pending}`}
        </div>
      {/each}
      {#each images as item, i (item)}
        {@const split = item.name.lastIndexOf('/') + 1}
        {@const status = tileStatus(item)}
        <button class="tile" onclick={() => show(i)}>
          <Picture {...item} />
          <strong title={item.name}><bdi>{item.name.slice(0, split)}</bdi><bdi>{item.name.slice(split)}</bdi></strong>
          {#if status}
            <span class="badge">
              <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d={status.path} />
              </svg>
              <span class="tooltip">{status.label}</span>
            </span>
          {/if}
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
      {#if open}{#key images[index]}
        {@const item = images[index]}
        <div class="detail">
          <Picture {...item} full />
          <section>
            <h2>{item.name}</h2>
            <button disabled={busy || !!replaying} onclick={() => {
              viewer?.close()
              generator?.copyFrom(item)
            }}>Copy to Generator</button>
            {#if item.replay}
              <span role="status">{replaying === item ? 'Replaying…' : 'Original missing'}</span>
              <p>Replay runs the saved prompt for the whole batch and restores only this image. Results may differ. Only replay trusted companions.</p>
              {#if !item.verified_position}<p>Only the batch position is known. The output node and file contents cannot be verified.</p>{/if}
              <button class="replay" disabled={busy || !!replaying} onclick={() => replay(item)}>
                {replaying === item ? 'Replaying…' : 'Replay to restore original'}
              </button>
              {#if failure?.item === item}<p role="alert">{failure.message}</p>{/if}
            {:else if item.changed === null}
              <span role="status">Restored by batch position. File contents could not be verified.</span>
            {:else if item.changed}
              <span role="status">Restored file differs from the first result. Metadata alone can change the file.</span>
            {/if}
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
  </div>
</div>
{:catch}
  <p role="alert">Couldn’t load the project. Check that Steersman is running and reload.</p>
{/await}

<style>
  :global(body) {
    color-scheme: dark;
    background: #141619;
    color: #f0f2f4;
    font: 1rem/1.5 system-ui, sans-serif;
    margin: 0;
    overflow-wrap: anywhere;
  }
  header + p { padding: 0 1.6rem }
  header { padding: 1rem 1.6rem; border-bottom: 1px solid #32383f; font-weight: 700 }
  .studio { display: grid; grid-template-columns: clamp(19rem, 28vw, 25rem) minmax(0,1fr) }
  aside, .gallery { min-width: 0; padding: 1.5rem }
  aside { background: #1d2025; border-right: 1px solid #32383f; min-height: calc(100dvh - 6.3rem) }
  .heading { display: flex; gap: 1rem; justify-content: space-between; align-items: center; margin-bottom: 1.25rem }
  .heading p { flex: none; font-size: .85rem; margin: 0 }
  .heading h1 { font-size: 1.1rem; margin: 0 }
  .placeholder { padding: .65rem; border-radius: .5rem; background: #1e2529; color: #b3c8c5; font-size: .8rem }
  .loading { width: 100%; aspect-ratio: 1; display: grid; place-items: center; border-radius: .35rem; background: #182023 }
  .spinner { width: 2rem; height: 2rem; border: 3px solid #39494a; border-top-color: #93dbcc; border-radius: 50%; animation: spin 1s linear infinite }
  @keyframes spin { to { transform: rotate(360deg) } }
  @media (prefers-reduced-motion: reduce) { .spinner { animation: none } }
  header, dt { color: #93dbcc; font-size: .8rem; letter-spacing: .08em; text-transform: uppercase }
  h1, h2, p { margin: .5rem 0 }
  p { color: #bbc0ca }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 13rem), 1fr)); gap: 1rem }
  strong { display: flex; font-size: .8rem; font-weight: 500; width: 100% }
  bdi { white-space: nowrap; overflow: hidden; text-overflow: ellipsis }
  bdi:first-child { color: #abb6bf }
  bdi:last-child { flex: none; max-width: 100% }
  :global(button) { color: inherit; font: inherit; background: #24282e; border: none; border-radius: .5rem; padding: .65rem; cursor: pointer }
  button:hover:not([aria-disabled=true]) { background: #353c45 }
  button.replay { background: #93dbcc; color: #101214; font-weight: 600 }
  button.replay:hover { background: #afeede }
  button:disabled { opacity: .65; cursor: wait }
  button:focus-visible { outline: 3px solid #93dbcc }
  button[aria-disabled=true] { color: #929aa5; cursor: default }
  .tile { position: relative; min-width: 0; text-align: left; display: flex; flex-direction: column; gap: .5rem }
  span { color: #ffcf89; font-size: .9rem }
  .badge, .tooltip { position: absolute; background: #101214; border-radius: .35rem; padding: .3rem }
  .badge { top: 1rem; right: 1rem; display: grid; box-shadow: 0 0 0 1px currentColor }
  .tooltip { top: 0; right: 0; width: max-content; max-width: 6.25rem; font-size: .75rem; opacity: 0; pointer-events: none }
  .badge:hover .tooltip, .tile:focus-visible .tooltip { opacity: 1; pointer-events: auto }
  dialog { color: inherit; background: #191c20; border: none; padding: 0; width: 96vw; max-width: 96vw; max-height: 96dvh; border-radius: .75rem }
  dialog::backdrop { background: #000c }
  dialog nav { margin: 0; display: flex; gap: .5rem; align-items: center; padding: .75rem; position: sticky; z-index: 1; top: 0; background: inherit; flex-wrap: wrap }
  dialog nav button:last-child { margin-left: auto }
  .detail { display: grid; grid-template-columns: minmax(0, 1fr) minmax(16rem, 26%); height: 80dvh }
  section { padding: 0 1rem; overflow: auto }
  h2 { font-size: 1.15rem }
  dd { margin: .2rem 0 1rem }
  code { white-space: pre-wrap }
  @media (max-width: 48rem) {
    .studio { display: block }
    aside, .gallery { padding: 1rem }
    aside { min-height: 0; border: 0; border-bottom: 1px solid #32383f }
    .grid { grid-template-columns: repeat(auto-fill,minmax(min(100%,9rem),1fr)); gap: .65rem }
    .detail { grid-template-columns: 100%; grid-template-rows: 48dvh auto; height: auto }
    dialog nav { font-size: .85rem; gap: .25rem; padding: .4rem }
    nav button { padding: .7rem .4rem }
  }
</style>
