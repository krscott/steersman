<script lang="ts">
  import { onDestroy, tick } from 'svelte'
  import Generator, { type GalleryImage } from './Generator.svelte'
  import Picture from './Picture.svelte'

  type TrashItem = {token: string, source: string, name: string, missing: boolean}
  let trash = $state<TrashItem[]>([])
  let trashView = $state<HTMLDialogElement>()
  let trashError = $state('')
  let trashButton = $state<HTMLButtonElement>()

  async function undo(item: TrashItem) {
    if (locked) return
    deleting = true
    trashError = ''
    try {
      const response = await fetch('/api/undo/' + item.token, {
        method: 'POST', redirect: 'error', headers: {'X-Steersman': 'undo'}
      })
      const result = await response.json()
      if (!response.ok) {
        if (response.status === 404) await load()
        trashError = result.detail
        return
      }
      const current = images.find(image => image.source === result.source)
      if (current) updateImage(current, result)
      else images = [result, ...images]
      trash = trash.filter(other => other !== item)
      deleting = false
      await tick()
      trashView?.querySelector('button')?.focus()
    } catch {
      trashError = 'Reload to check whether the output was restored.'
    } finally {
      deleting = false
    }
  }

  let images = $state<GalleryImage[]>([])
  async function load(): Promise<string> {
    const response = await fetch('/api/project', {cache: 'no-store'})
    if (!response.ok) throw new Error(response.statusText)
    const data = await response.json()
    const current = new Map(images.map(image => [image.source, image]))
    images = data.images.map((updated: GalleryImage) => {
      const item = current.get(updated.source)
      if (!item) return updated
      updateImage(item, updated)
      return item
    })
    selected = selected.filter(item => images.includes(item))
    if (review && !images.includes(review.item)) review = undefined
    if (failure && !images.includes(failure.item)) failure = undefined
    trash = data.trash
    return data.name
  }

  const project = load()
  let generator = $state<ReturnType<typeof Generator>>()
  let busy = $state(false)
  let pending = $state(0)
  let viewer = $state<HTMLDialogElement>()
  let index = $state(0)
  let browsing = $state<GalleryImage[]>([])
  let kind = $state('')
  let search = $state('')
  let favorites = $state(false)
  let tag = $state('')
  let searchBox = $state<HTMLInputElement>()
  let grid = $state<HTMLDivElement>()
  let tagInput = $state<HTMLInputElement>()
  const tags = $derived([...new Set(images.flatMap(item => item.tags))].sort())
  const query = $derived(search.trim().toLowerCase())
  const inputQuery = $derived(JSON.stringify(query).slice(1, -1))
  let batchId = $state<string>()
  let backButton = $state<HTMLButtonElement>()

  function batchLabel(item: GalleryImage) {
    return `${item.batch_id} · ${item.batch_position} of ${item.batch_size}`
  }

  async function showBatch(id?: string) {
    batchId = id
    if (hidden) clearSelection()
    await tick()
    if (id === undefined) searchBox?.focus()
    else backButton?.focus()
  }

  const visible = $derived(images.filter(item =>
    batchId !== undefined ? item.batch_id === batchId :
    (!kind || item.kind === kind) && (!favorites || item.favorite) && (!tag || item.tags.includes(tag)) &&
    (!query || [item.name, batchLabel(item), item.seed, ...item.models, ...item.tags]
      .some(value => value?.toLowerCase().includes(query)) || item.inputs.toLowerCase().includes(inputQuery))))

  let expanded = $state(matchMedia('(min-width: 68rem)').matches)
  let detailsToggle = $state<HTMLButtonElement>()
  let favoriteButton = $state<HTMLButtonElement>()
  let saving = $state(false)
  let replaying = $state<GalleryImage>()
  let noticeText = $state('')

  type Deletion = {
    items: GalleryImage[]
    outputs: {name: string, files: string[], downstream: string[]}[]
    confirmation: string
  }
  let selecting = $state(false)
  let selected = $state<GalleryImage[]>([])
  let deletion = $state<Deletion>()
  let deleting = $state(false)
  let confirmation = $state<HTMLDialogElement>()
  const selection = $derived(new Set(selected))
  const hidden = $derived(selected.length - visible.filter(item => selection.has(item)).length)

  const detail = $derived(selected.length === 1 && !hidden ? selected[0] : undefined)
  let draft = $state('')
  $effect(() => {
    // Discard unfinished tags when the inspected image changes.
    detail
    draft = ''
  })

  let anchor = $state<GalleryImage>()

  function clearSelection() {
    selected = []
    anchor = undefined
    selecting = false
  }

  async function follow(item: GalleryImage) {
    if (!visible.includes(item)) {
      kind = search = tag = ''
      favorites = false
      batchId = undefined
    }
    pick(item)
    await tick()
    grid?.querySelectorAll<HTMLButtonElement>('button.tile')[visible.indexOf(item)]?.focus()
  }

  function pick(item: GalleryImage) {
    anchor = item
    selected = [item]
  }

  // A click can follow pointerup, even after a long press.
  let touch: PointerEvent | 'ignore' | undefined
  let hold: number | undefined

  function cancelTouch() {
    window.clearTimeout(hold)
    if (touch) touch = 'ignore'
  }

  onDestroy(cancelTouch)

  function startPress(event: PointerEvent, item: GalleryImage) {
    window.clearTimeout(hold)
    if (event.pointerType !== 'touch') {
      touch = undefined
      return
    }
    if (!event.isPrimary || deleting) {
      touch = 'ignore'
      return
    }
    touch = event
    if (selecting) return
    const tile = event.currentTarget
    hold = window.setTimeout(() => {
      touch = 'ignore'
      if (!(tile instanceof Element) || !tile.isConnected || deleting || viewer?.open) return
      selecting = true
      pick(item)
    }, 500)
  }

  function choose(i: number, event: MouseEvent | KeyboardEvent) {
    if (deleting) return
    const item = visible[i]
    if (event.shiftKey) {
      const start = anchor ? visible.indexOf(anchor) : -1
      if (start < 0) pick(item)
      else selected = visible.slice(Math.min(start, i), Math.max(start, i) + 1)
      return
    }
    if (event instanceof MouseEvent && !selecting && !event.ctrlKey && !event.metaKey) {
      const doubleClick = event.detail === 2 && anchor === item
      if ((event.detail && touch instanceof PointerEvent) || doubleClick) show(i)
      else pick(item)
      return
    }
    anchor = item
    selected = selection.has(item) ? selected.filter(other => other !== item) : [...selected, item]
  }

  async function remove(items: GalleryImage[], approval?: Deletion) {
    if (locked || !items.length) return
    deleting = true
    noticeText = ''
    try {
      const response = await fetch('/api/delete', {
        method: 'POST', redirect: 'error',
        headers: {'X-Steersman': 'delete', 'Content-Type': 'application/json'},
        body: JSON.stringify({
          selected: items.map(({source, revision, original}) => ({source, revision, original})),
          confirmation: approval?.confirmation
        })
      })
      const result = await response.json()
      if (!response.ok) {
        confirmation?.close()
        viewer?.close()
        noticeText = typeof result.detail === 'string' ? result.detail : 'Check the selection and try again.'
      } else if (!Array.isArray(result)) {
        // A later fullscreen transition would cover the modal warning.
        if (viewer?.open) {
          await enteringFullscreen
          if (!viewer.open) return
        }
        deletion = {...result, items}
        deleting = false
        await tick()
        confirmation?.showModal()
      } else {
        confirmation?.close()
        await exitViewerFullscreen()
        viewer?.close()
        browsing = []
        const position = visible.findIndex(item => items.includes(item))
        const tokens = new Set(result.map((entry: TrashItem) => entry.token))
        const restoredElsewhere = trash.some(entry => !tokens.has(entry.token))
        trash = result
        const removed = new Set(trash.map(item => item.source))
        images = images.filter(item => !removed.has(item.source))
        if (review && removed.has(review.item.source)) review = undefined
        if (failure && removed.has(failure.item.source)) failure = undefined
        clearSelection()
        if (restoredElsewhere) await load()
        deleting = false
        await tick()
        if (visible.length) focusResult(Math.max(0, position))
        else trashButton?.focus()
      }
    } catch {
      confirmation?.close()
      viewer?.close()
      noticeText = 'Couldn’t confirm deletion status. Reload the gallery to check.'
    } finally {
      deleting = false
    }
  }

  const locked = $derived(deleting || saving || !!pending || !!replaying)

  async function save(item: GalleryImage, favorite: boolean, tags: string[]) {
    if (locked) return
    saving = true
    noticeText = ''
    try {
      const response = await fetch('/api/metadata/' + item.source, {
        method: 'POST', redirect: 'error',
        headers: {'X-Steersman': 'metadata', 'Content-Type': 'application/json'},
        body: JSON.stringify({revision: item.revision, favorite, tags})
      })
      const result = await response.json()
      if (!response.ok) {
        const message = typeof result.detail === 'string' ? result.detail : 'Check your tags and try again.'
        noticeText = `Couldn’t save ${item.name}. ${message}`
        return
      }
      const wasDetail = detail === item
      if (wasDetail && tags.length !== item.tags.length) {
        if (tags.length > item.tags.length) {
          draft = ''
          if (document.activeElement?.closest('.organize form')) tagInput?.focus()
        } else if (document.activeElement?.matches('.chip')) {
          favoriteButton?.focus()
        }
      }
      const focused = document.activeElement
      const position = visible.indexOf(item)
      updateImage(item, result)
      if (wasDetail && !viewer?.open && !visible.includes(item)) {
        clearSelection()
      }
      await tick()
      if (focused && focused !== document.body && !focused.isConnected && document.activeElement === document.body) {
        focusResult(position)
      }
    } catch {
      noticeText = `Couldn’t confirm save for ${item.name}. Reload the gallery to check.`
    } finally {
      saving = false
    }
  }

  function focusResult(position: number) {
    const tiles = grid?.querySelectorAll<HTMLButtonElement>('button.tile')
    const next = tiles?.[Math.min(position, tiles.length - 1)]
    if (next) {
      next.focus({preventScroll: true})
      next.scrollIntoView({block: 'center'})
    } else searchBox?.focus()
  }

  // Let the window and gallery grid return to their normal size before scrolling.
  async function exitViewerFullscreen() {
    if (viewer?.contains(document.fullscreenElement)) {
      await document.exitFullscreen().catch(() => {})
    }
  }

  async function closeViewer() {
    if (!browsing.length) return
    await exitViewerFullscreen()
    if (viewer?.open || !browsing.length) return
    const current = visible.indexOf(browsing[index])
    if (current < 0) clearSelection()
    browsing = []
    // Remove the fullscreen stage before focusing outside it.
    await tick()
    if (viewer?.open) return
    const focus = document.activeElement
    if (focus === document.body || focus?.matches('button.tile, .filters button') || viewer?.contains(focus)) {
      focusResult(current < 0 ? index : current)
    }
  }

  let failure = $state<{item: GalleryImage, message: string}>()

  const badges = {
    missing: { label: 'Original missing', path: 'M3 3l18 18M8 3h11a2 2 0 0 1 2 2v11M3 8v11a2 2 0 0 0 2 2h11M3 17l5-5 4 4' },
    replaying: { label: 'Replaying…', path: 'M3 10a9 9 0 1 1 1 7M3 4v6h6' },
    review: { label: 'Review sources', path: 'M10 3a7 7 0 1 0 0 14a7 7 0 1 0 0-14M15 15l6 6' },
    failed: { label: 'Replay failed', path: 'M12 3 2 21h20ZM12 10v4m0 3v.1' },
    changed: { label: 'Restored file differs', path: 'M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18ZM12 11v5m0-9v.1' }
  }

  function tileStatus(item: GalleryImage) {
    if (replaying === item) return badges.replaying
    if (failure?.item === item) return badges.failed
    if (review?.item === item) return badges.review
    if (!item.original) return badges.missing
    return item.changed ? badges.changed : null
  }

  type Approval = {consumer: string, field: string, path: string, expected: string, actual: string | null, restore: boolean}
  let review = $state<{item: GalleryImage, accepted: Approval[], pending: Approval[]}>()

  function updateImage(item: GalleryImage, result: GalleryImage) {
    Object.assign(item, result)
    if (result.original && failure?.item === item) failure = undefined
    if (result.original && review?.item === item) review = undefined
  }

  function quoted(value: string) {
    return JSON.stringify(value).replace(/[^ -~]/gu,
      char => '\\u{' + char.codePointAt(0)!.toString(16) + '}')
  }

  async function replay(item: GalleryImage, accepted: Approval[] = []) {
    if (pending || replaying || !item.replay) return
    detailsToggle?.focus({preventScroll: true})
    failure = undefined
    review = undefined
    replaying = item
    try {
      const response = await fetch(item.replay, {
        method: 'POST', redirect: 'error', headers: {'X-Steersman': 'replay', 'Content-Type': 'application/json'},
        body: JSON.stringify(accepted)
      })
      const result = await response.json()
      if (response.ok) updateImage(item, result)
      else if (response.status === 428) review = {item, accepted, pending: result.detail}
      else failure = {item, message: result.detail}
      if (accepted.some(input => input.restore)) {
        // Upstream restores survive a later warning or failure.
        try {
          const response = await fetch('/api/project', {cache: 'no-store'})
          if (!response.ok) throw new Error(response.statusText)
          const snapshot = await response.json()
          const current = new Map(images.map(image => [image.source, image]))
          for (const updated of snapshot.images) {
            const image = current.get(updated.source)
            if (image) updateImage(image, updated)
          }
        } catch {
          noticeText = 'Couldn’t refresh source images. Reload the gallery to check completed restores.'
        }
      }
    } catch {
      failure = {item, message: 'Connection lost. Check ComfyUI history and reload the gallery before replaying again.'}
    } finally {
      replaying = undefined
    }
  }

  function prepend(items: GalleryImage[]) {
    images = [...items, ...images]
  }

  function select(next: number) {
    if (next < 0 || next >= browsing.length) return
    index = next
    pick(browsing[index])
  }

  let enteringFullscreen: Promise<void> | undefined

  function fullscreen(stage: HTMLElement) {
    // A dialog cannot itself enter fullscreen. Give each opening its own stage.
    stage.focus()
    function changed() {
      if (document.fullscreenElement !== stage && stage.isConnected) {
        confirmation?.close()
        viewer?.close()
      }
    }
    stage.addEventListener('fullscreenchange', changed)
    if (document.fullscreenEnabled) {
      // The modal already fills the viewport if the request is denied.
      enteringFullscreen = stage.requestFullscreen().catch(() => {})
    }
    return {destroy() {
      enteringFullscreen = undefined
      stage.removeEventListener('fullscreenchange', changed)
    }}
  }

  function show(i: number) {
    if (deleting || !visible[i]) return
    browsing = visible
    viewer?.showModal()
    select(i)
  }

  function navigate(event: KeyboardEvent) {
    if (event.isComposing || event.defaultPrevented || confirmation?.open || trashView?.open) return
    if (event.target instanceof Element && event.target.closest('input,textarea,select,form,aside,[contenteditable]')) return
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    if (event.key === 'Delete' && !event.repeat) {
      const items = viewer?.open ? browsing.slice(index, index + 1) : selected
      if (items.length && !locked) {
        event.preventDefault()
        void remove(items)
      }
    }
    if (!viewer?.open || deleting) return
    if (event.key === 'ArrowLeft') select(index - 1)
    if (event.key === 'ArrowRight') select(index + 1)
  }
</script>

<svelte:window onkeydown={navigate}
  onpointerdowncapture={event => { if (!event.isPrimary) cancelTouch() }}
  onpointerup={() => window.clearTimeout(hold)}
  onpointercancel={cancelTouch} onblur={cancelTouch} />
<header>Steersman</header>
{#await project}
  <p>Opening project…</p>
{:then name}
<div class="studio">
  <aside>
    <Generator {images} bind:this={generator} bind:busy replaying={!!replaying || saving || deleting} onPending={count => pending = count} onSaved={prepend} />
  </aside>
  <div class="workspace">
  <div class="gallery">
    <div class="heading">
      <h1>{name}</h1>
      <p aria-live="polite">{visible.length} of {images.length} {images.length === 1 ? 'item' : 'items'}</p>
    </div>
    <div class="filters">
      {#if batchId !== undefined}
        <button disabled={saving || deleting} bind:this={backButton} onclick={() => showBatch()}>← Back to gallery</button>
        <span>Showing one batch</span>
      {:else}
        <select aria-label="Media type" bind:value={kind}>
          <option value="">All</option><option value="media">Images</option><option value="text">Text</option>
        </select>
        <input type="search" aria-label="Search gallery" placeholder="Search gallery" bind:this={searchBox} bind:value={search} />
        <select aria-label="Filter by tag" bind:value={tag}>
          <option value="">All tags</option>
          {#if tag && !tags.includes(tag)}<option value={tag}>{tag}</option>{/if}
          {#each tags as label}<option value={label}>{label}</option>{/each}
        </select>
        <button aria-pressed={favorites} onclick={() => favorites = !favorites}>★ Favorites</button>
        <button disabled={!kind && !search && !tag && !favorites} onclick={() => {
          kind = search = tag = ''
          favorites = false
          searchBox?.focus()
        }}>Clear</button>
      {/if}
      <button class="mode" disabled={deleting || !images.length} aria-pressed={selecting} onclick={() => {
        if (selecting) clearSelection()
        else selecting = true
      }}>{selecting ? 'Cancel selection' : 'Select'}</button>
      <span role="status">{selected.length} selected · {hidden} hidden</span>
      <button disabled={deleting || !detail} onclick={() => detail && show(visible.indexOf(detail))}>Open</button>
      <button class="danger" aria-disabled={locked || !selected.length} onclick={() => remove(selected)}>Delete</button>
      <button bind:this={trashButton} disabled={deleting} onclick={() => {
        trashError = ''
        trashView?.showModal()
      }}>Trash ({trash.length})</button>
    </div>
    <p>Tap or double-click to open. Hold to select. Press I on a tile for Details. In Select mode, use Open or Enter. Delete includes hidden selections. Undo in Trash until the server stops.</p>
    <dialog class="delete" bind:this={trashView} aria-label="Trash" oncancel={event => { if (deleting) event.preventDefault() }}>
      <nav><h2>Trash</h2><button disabled={deleting} onclick={() => trashView?.close()}>Close</button></nav>
      <p>Trash empties when the Steersman server stops normally, including Ctrl+C. Closing this tab keeps Trash.</p>
      {#if trashError}<p role="alert">{trashError}</p>{/if}
      {#each trash as item (item.token)}
        <p><code>{quoted(item.name)}</code>{item.missing ? ' · Original missing' : ''}
          <button disabled={locked} aria-label={'Undo deletion of ' + item.name} onclick={() => undo(item)}>Undo</button>
        </p>
      {:else}
        <p>Trash is empty.</p>
      {/each}
    </dialog>
    <dialog class="delete" bind:this={confirmation} aria-labelledby="delete-title"
      oncancel={event => { if (deleting) event.preventDefault() }} onclose={() => deletion = undefined}>
      {#if deletion}
        {@const approval = deletion}
        <h2 id="delete-title">Deletion may prevent Replay</h2>
        <p>Only selected outputs move to Trash. Undo restores one output at a time. If you restore a dependent output, also restore its sources before the server stops.</p>
        {#each approval.outputs as output}
          <h3>{quoted(output.name)}{output.files.includes(output.name) ? '' : ' · Original missing'}</h3>
          <ul>{#each output.files as file}<li><code>{quoted(file)}</code></li>{/each}</ul>
          {#if output.downstream.length}
            <strong>Replay may fail for these dependent outputs</strong>
            <ul>{#each output.downstream as name}<li><code>{quoted(name)}</code>{approval.items.some(item => item.name === name) ? ' · Selected' : ''}</li>{/each}</ul>
          {/if}
        {/each}
        <nav>
          <button disabled={deleting} onclick={() => confirmation?.close()}>Cancel</button>
          <button class="danger" disabled={deleting} onclick={() => remove(approval.items, approval)}>Delete</button>
        </nav>
      {/if}
    </dialog>
    {#if noticeText && !browsing.length}
      <div class="notice" role="alert">
        {noticeText}
        <button onclick={() => {
          noticeText = ''
          detailsToggle?.focus({preventScroll: true})
        }}>Dismiss</button>
      </div>
    {/if}
  {#if batchId !== undefined && !visible.length}
    <p role="status">No images remain in this batch.</p>
  {:else if images.length || pending}
    {#if !visible.length && !pending}<p>No matching items. Clear filters to see all items.</p>{/if}
    <div class="grid" bind:this={grid}>
      {#each Array(batchId === undefined ? pending : 0) as _, i}
        <div class="tile placeholder" aria-hidden="true">
          <div class="loading"><div class="spinner"></div></div>
          {pending === 1 ? 'Generating…' : `Image ${i + 1} of ${pending}`}
        </div>
      {/each}
      {#each visible as item, i (item)}
        {@const split = item.name.lastIndexOf('/') + 1}
        {@const status = tileStatus(item)}
        {@const related = detail && detail.batch_size !== '1' && detail.batch_id === item.batch_id}
        <button class="tile" class:related aria-pressed={selection.has(item)} aria-disabled={deleting}
          onkeydown={event => {
            if (event.key.toLowerCase() === 'i' && !event.altKey && !event.ctrlKey && !event.metaKey && !event.isComposing && !deleting) {
              pick(item)
              expanded = true
              detailsToggle?.focus()
              return
            }
            if (event.key !== 'Enter' && event.key !== ' ') return
            event.preventDefault()
            if (event.repeat) return
            if (event.key === 'Enter') show(i)
            else choose(i, event)
          }}
          onpointerdown={event => startPress(event, item)}
          onpointermove={event => {
            if (touch instanceof PointerEvent && event.pointerId === touch.pointerId &&
                Math.hypot(event.clientX - touch.clientX, event.clientY - touch.clientY) > 8) cancelTouch()
          }}
          oncontextmenu={event => {
            if (touch && (!(event instanceof PointerEvent) || event.pointerType === 'touch')) event.preventDefault()
          }}
          onclick={event => {
            if (!event.detail || touch !== 'ignore') choose(i, event)
            touch = undefined
          }}>
          <Picture {...item} />
          {#if selection.has(item)}<span class="check" aria-hidden="true">✓</span>{/if}
          <strong title={item.name}>
            <span class="path"><bdi>{item.name.slice(0, split)}</bdi><bdi>{item.name.slice(split)}</bdi></span>
            {#if related}
              <span class="position" role="img" aria-label={`Batch image ${item.batch_position} of ${item.batch_size}`}>{item.batch_position}/{item.batch_size}</span>
            {/if}
          </strong>
          {#if item.favorite}<span class="star" role="img" aria-label="Favorite">★</span>{/if}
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
    <dialog class="viewer" bind:this={viewer} aria-label="Image viewer" aria-keyshortcuts="ArrowLeft ArrowRight Delete Escape"
      onclose={() => { if (!viewer?.open) closeViewer() }}
      oncancel={event => { if (deleting) event.preventDefault() }}>
      {#if browsing.length}
        <button class="stage" use:fullscreen disabled={deleting} onclick={() => viewer?.close()}
          aria-live="polite" aria-atomic="true">
          <span class="sr-only">Return to gallery. {index + 1} of {browsing.length}.</span>
          {#key browsing[index]}
            <Picture {...browsing[index]} full />
          {/key}
        </button>
      {/if}
    </dialog>
  {:else}
    <h2>No tracked items</h2>
    <p>Open a project with Steersman companion files for images or text.</p>
  {/if}
  </div>
  <aside tabindex="-1" class="details" aria-label="Image details" class:expanded>
    <button class="toggle" bind:this={detailsToggle} aria-expanded={expanded} aria-controls="inspector" onclick={() => expanded = !expanded}>
      Details {expanded ? '−' : '+'}
    </button>
    <div id="inspector" hidden={!expanded}>
      {#if detail}
        {#key detail}
          {@const item = detail}
          <section tabindex="-1">
            <h2>{item.name}</h2>
            {#if batchId === undefined && item.batch_size !== '1'}
              <button disabled={deleting} onclick={() => showBatch(item.batch_id)}>Show batch</button>
            {/if}
            <button disabled={busy || locked} onclick={() => generator?.copyFrom(item)}>Copy to Generator</button>
            <button disabled={busy || locked || !item.original} onclick={() => generator?.useInput(item)}>Use as input</button>
            {#each [
              {label: 'Inputs', links: images.filter(other => item.dependencies.includes(other.name))},
              {label: 'Used by', links: images.filter(other => other.dependencies.includes(item.name))}
            ] as group}
              {#if group.links.length}
                <h3>{group.label}</h3>
                {#each group.links as link}
                  <button class="relation" disabled={locked} onclick={() => follow(link)}>
                    <span><Picture {...link} /></span>
                    <bdi>{link.name}{link.original ? '' : ' · Original missing'}</bdi>
                  </button>
                {/each}
              {/if}
            {/each}
            {#if item.replay}
              <span role="status">{replaying === item ? 'Replaying…' : 'Original missing'}</span>
              <p>Replay runs whole batches to restore this item and missing source originals. Results may differ. Only replay trusted companions.</p>
              {#if !item.verified_position}<p>Only the batch position is known. The output node and file contents cannot be verified.</p>{/if}
              {#if review?.item === item}
                {@const request = review}
                {@const changed = request.pending.some(input => input.actual)}
                <div class="review" role="alert">
                  <strong>{changed ? 'Source bytes have changed' : 'Review sources'}</strong>
                  <p>ComfyUI will receive entire files, including metadata. Only approve paths you trust.</p>
                  {#each request.pending as input}
                    <p>{input.restore ? 'Restore and upload' : 'Upload'} <code dir="ltr">{quoted(input.path)}</code> for <code dir="ltr">{quoted(input.field)}</code> in <code dir="ltr">{quoted(input.consumer)}</code></p>
                    {#if input.actual}
                      <span>Recorded SHA-256</span><br/><code>{input.expected}</code><br/>
                      <span>Current SHA-256</span><br/><code>{input.actual}</code>
                    {/if}
                  {/each}
                </div>
                <button onclick={() => { detailsToggle?.focus({preventScroll: true}); review = undefined }}>Cancel</button>
                <button class="replay" disabled={busy || locked} onclick={() => replay(item, [...request.accepted, ...request.pending])}>
                  {changed ? 'Use changed source' : 'Approve and replay'}
                </button>
              {:else}
              <button class="replay" disabled={busy || locked} onclick={() => replay(item)}>
                {replaying === item ? 'Replaying…' : 'Replay to restore original'}
              </button>
              {/if}
              {#if failure?.item === item}<p role="alert">{failure.message}</p>{/if}
            {:else if item.changed === null}
              <span role="status">Restored by batch position. File contents could not be verified.</span>
            {:else if item.changed}
              <span role="status">Restored file differs from the first result. Metadata alone can change the file.</span>
            {/if}
            <div class="organize">
              <button bind:this={favoriteButton} aria-pressed={item.favorite} aria-disabled={locked}
                onclick={() => save(item, !item.favorite, item.tags)}>★ Favorite</button>
              <form onsubmit={event => {
                event.preventDefault()
                const label = draft.trim()
                if (label && !item.tags.includes(label)) save(item, item.favorite, [...item.tags, label])
              }}>
                <input aria-label="New tag" placeholder="New tag" bind:this={tagInput} bind:value={draft} readonly={saving} />
                <button aria-disabled={locked} disabled={!draft.trim() || item.tags.includes(draft.trim())}>Add</button>
              </form>
              {#each item.tags as label, i}
                <button class="chip" aria-label={'Remove tag ' + label} aria-disabled={locked}
                  onclick={() => save(item, item.favorite, item.tags.filter((_, j) => i !== j))}>{label} ×</button>
              {/each}
              <small role="status">{saving ? 'Saving…' : locked ? 'Editing available after generation or replay.' : ''}</small>
            </div>
            <dl>
              <dt>Batch</dt><dd>{batchLabel(item)}</dd>
              {#if item.seed !== null}<dt>Seed</dt><dd>{item.seed}</dd>{/if}
              <dt>Models</dt><dd>{item.models.join(', ') || 'None'}</dd>
              <dt>Resolved inputs</dt><dd><code>{item.inputs}</code></dd>
            </dl>
          </section>
        {/key}
      {:else if hidden}
        <p>Selection includes hidden images. Clear filters or select one visible image.</p>
      {:else}
        <p>{selected.length ? 'Select only one item to see its details.' : 'Select an item to see its details.'}</p>
      {/if}
    </div>
  </aside>
  </div>
</div>
{:catch}
  <p role="alert">Couldn’t load the project. Check that Steersman is running and reload.</p>
{/await}

<style>
  :global(html) { scrollbar-gutter: stable }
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
  .studio > aside { background: #1d2025; border-right: 1px solid #32383f; min-height: calc(100dvh - 6.3rem) }
  .heading { display: flex; gap: 1rem; justify-content: space-between; align-items: center; margin-bottom: 1.25rem }
  .heading p { flex: none; font-size: .85rem; margin: 0 }
  .heading h1 { font-size: 1.1rem; margin: 0 }
  .relation { display: grid; grid-template-columns: 7rem 1fr; gap: .6rem; align-items: center; text-align: left; overflow-wrap: anywhere; width: 100% }
  .filters, form { display: flex; gap: .5rem; flex-wrap: wrap; margin-bottom: 1rem }
  .filters [role="status"] { align-self: center; flex-basis: 20ch; font-variant-numeric: tabular-nums }
  input, select { min-width: 0; box-sizing: border-box; font: inherit; color: inherit; background: #141619; border: 1px solid #48515c; border-radius: .5rem; padding: .6rem }
  input { flex: 1 1 9rem }
  select { flex: 1 1 7rem; max-width: 12rem }
  .notice { position: sticky; top: 0; z-index: 2; background: #33261d; color: #ffcf89; padding: .65rem }
  .organize { margin-top: 1rem; padding-block: 1rem; border-block: 1px solid #32383f }
  form { margin: .65rem 0 }
  form input { flex-basis: 5rem }
  .organize small { display: block; min-height: 1.5em }
  .chip { font-size: .85rem; padding: .4rem .65rem; margin: .15rem; max-width: 100%; color: #93dbcc }
  .mode { width: 10rem }
  .filters span { min-width: min(100%, 27ch); align-self: center; font-variant-numeric: tabular-nums }
  .check { position: absolute; bottom: 2.5rem; left: 1rem; background: #ffcf89; color: #101214; padding: .2rem .45rem; border-radius: 50%; pointer-events: none }
  .star { position: absolute; left: 1rem; top: 1rem; background: #101214; padding: .2rem .4rem; font-size: 1rem; border-radius: .35rem }
  button[aria-pressed=true] { color: #ffcf89; box-shadow: inset 0 0 0 1px currentColor }
  .filters button:disabled, form button:disabled { cursor: default }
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
  .path { display: flex; min-width: 0; color: inherit; font-size: inherit }
  bdi:first-child { color: #abb6bf }
  .related::after { content: ''; position: absolute; bottom: 3px; inset-inline: .65rem; height: 2px; background: #93dbcc; border-radius: 1px }
  .position { color: #93dbcc; font-size: inherit; margin-left: auto; padding-left: .4rem; max-width: 50%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex-shrink: 0 }
  bdi:last-child { flex: none; max-width: 100% }
  :global(button) { color: inherit; font: inherit; background: #24282e; border: none; border-radius: .5rem; padding: .65rem; cursor: pointer }
  button:hover:not([aria-disabled=true]) { background: #353c45 }
  .review { padding: .75rem; margin-block: .75rem; background: #33261d; border-radius: .5rem; font-size: .9rem }
  button.replay { background: #93dbcc; color: #101214; font-weight: 600 }
  button.replay:hover { background: #afeede }
  button:disabled { opacity: .65; cursor: wait }
  button:focus-visible { outline: 3px solid #93dbcc }
  button[aria-disabled=true] { color: #929aa5; cursor: default }
  .tile { user-select: none; -webkit-touch-callout: none; position: relative; min-width: 0; text-align: left; display: flex; flex-direction: column; gap: .5rem }
  span { color: #ffcf89; font-size: .9rem }
  .badge, .tooltip { position: absolute; background: #101214; border-radius: .35rem; padding: .3rem }
  .badge { top: 1rem; right: 1rem; display: grid; box-shadow: 0 0 0 1px currentColor }
  .tooltip { top: 0; right: 0; width: max-content; max-width: 6.25rem; font-size: .75rem; opacity: 0; pointer-events: none }
  .badge:hover .tooltip, .tile:focus-visible .tooltip { opacity: 1; pointer-events: auto }
  dialog { color: inherit; background: #191c20; border: none; padding: 0; width: 96vw; max-width: 96vw; max-height: 96dvh; border-radius: .75rem }
  dialog.delete { width: min(34rem, 92vw); box-sizing: border-box; padding: 1rem; overflow-wrap: anywhere }
  .delete nav { top: auto; bottom: 0; padding-inline: 0 }
  .delete strong, button.danger { color: #ffa794 }
  .delete h3 { white-space: pre-wrap }
  dialog::backdrop { background: #000c }
  dialog nav { margin: 0; display: flex; gap: .5rem; align-items: center; padding: .75rem; position: sticky; z-index: 1; top: 0; background: inherit; flex-wrap: wrap }
  .delete nav > button:last-of-type { margin-left: auto }
  :global(html):has(.viewer[open]) { overflow: hidden; scrollbar-gutter: auto }
  .viewer { position: fixed; inset: 0; margin: 0; width: 100%; height: 100dvh; max-width: none; max-height: none; background: black; border-radius: 0; overflow: hidden }
  button.stage, button.stage:hover { position: absolute; inset: 0; width: 100%; height: 100%; background: black; padding: 0; border-radius: 0; outline: none }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%) }
  .workspace { display: grid; grid-template-columns: minmax(0, 1fr) auto; min-width: 0 }
  .details { position: sticky; top: 0; align-self: start; background: #1d2025; padding: .5rem; border-left: 1px solid #32383f }
  .details.expanded { width: clamp(17rem, 24vw, 24rem); height: 100dvh; box-sizing: border-box; display: flex; flex-direction: column }
  .toggle { width: 100%; color: #93dbcc; font-weight: 600 }
  #inspector { min-height: 0 }
  #inspector:not([hidden]) { display: grid; grid-template-rows: minmax(0,1fr); flex: 1 }
  section, #inspector > p { overflow: auto; padding: .5rem }
  @media (width < 68rem) {
    :global(html):not(:has(.details:focus-within)) { scroll-padding-bottom: 4rem }
    :global(html):has(.details.expanded:not(:focus-within)) { scroll-padding-bottom: 45dvh }
    .gallery > .notice { position: fixed; inset: 0 0 auto; max-height: 30dvh; overflow: auto }
    .workspace { display: flex; flex-direction: column }
    .gallery { flex: 1 }
    .details, .details.expanded { align-self: stretch; top: auto; bottom: 0; width: auto; border: 0; border-top: 1px solid #32383f }
    .details.expanded { height: 45dvh }
  }
  h2 { font-size: 1.15rem }
  dd { margin: .2rem 0 1rem }
  code { white-space: pre-wrap }
  @media (max-width: 48rem) {
    .studio { display: block }
    aside, .gallery { padding: 1rem }
    .studio > aside { min-height: 0; border: 0; border-bottom: 1px solid #32383f }
    .grid { grid-template-columns: repeat(auto-fill,minmax(min(100%,9rem),1fr)); gap: .65rem }
    dialog nav { font-size: .85rem; gap: .25rem; padding: .4rem }
    nav button { padding: .7rem .4rem }
  }
</style>
