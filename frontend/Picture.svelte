<script lang="ts">
  let {kind, name, original, preview, full = false}: {
    kind: string
    name: string
    original: string | null
    preview: string | null
    full?: boolean
  } = $props()
  async function read(url: string) {
    const response = await fetch(url)
    if (!response.ok) throw new Error()
    return response.text()
  }
  let failed = $state(false)
  let previewFailed = $state(false)
</script>

<span class="picture" class:full>
  {#if kind === 'text' && original}
    {#await read(original)}
      Loading text…
    {:then text}
      <span class="text">{full ? text : text.slice(0, 500)}</span>
    {:catch}
      Text unavailable
    {/await}
  {:else if original && !failed && (full || !preview || previewFailed)}
    <img src={original} alt={full ? name : ''} loading={full ? 'eager' : 'lazy'} onerror={() => failed = true} />
  {:else if preview && !previewFailed}
    <img src={preview} alt={full ? `Preview of ${name}` : ''} loading={full ? 'eager' : 'lazy'}
      onerror={() => previewFailed = true} />
  {:else}
    {#if full}<span role="img" aria-label={`Image unavailable: ${name}`}></span>{:else}No preview{/if}
  {/if}
</span>

<style>
  .picture { display: grid; place-items: center; width: 100%; aspect-ratio: 1; background: #0c0d10; color: #bec5ce; border-radius: .35rem; position: relative }
  .full { aspect-ratio: auto; height: 100%; background: black; border-radius: 0 }
  .text { position: absolute; inset: .65rem; white-space: pre-wrap; overflow-wrap: anywhere; text-align: left; line-height: 1.45; overflow: hidden; font-weight: normal }
  .full .text { inset: 6%; max-width: 72ch; margin: auto; overflow: auto; font-size: 1.2rem; user-select: text }
  img { position: absolute; width: 100%; height: 100%; object-fit: contain }
</style>
