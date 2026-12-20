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

<div class:full>
  {#if original && !failed && (full || !preview || previewFailed)}
    <img src={original} alt={full ? name : ''} loading={full ? 'eager' : 'lazy'} onerror={() => failed = true} />
  {:else if preview && !previewFailed}
    <img src={preview} alt={full ? name : ''} loading={full ? 'eager' : 'lazy'}
      onerror={() => previewFailed = true} />
    {#if full}<small>Preview · Original {failed ? 'unavailable' : 'missing'}</small>{/if}
  {:else}
    {full ? 'Image unavailable' : 'No preview'}
  {/if}
</div>

<style>
  div { display: grid; place-items: center; width: 100%; aspect-ratio: 1; background: #0c0d10; color: #bec5ce; border-radius: .35rem; position: relative }
  .full { aspect-ratio: auto; height: 100%; background: black; border-radius: 0 }
  img { position: absolute; width: 100%; height: 100%; object-fit: contain }
  small { position: absolute; bottom: .5rem; background: #101214e6; padding: .3rem .6rem }
</style>
