<script lang="ts">
  let {name, original, preview, full = false}: {
    name: string
    original: string | null
    preview: string | null
    full?: boolean
  } = $props()
  let failed = $state(false)
  let previewFailed = $state(false)
</script>

<span class="picture" class:full>
  {#if original && !failed && (full || !preview || previewFailed)}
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
  img { position: absolute; width: 100%; height: 100%; object-fit: contain }
</style>
