<script lang="ts">
  async function projectName(): Promise<string> {
    const response = await fetch('/api/project')
    if (!response.ok) throw new Error(response.statusText)
    return (await response.json()).name
  }
</script>

<h1>Steersman</h1>
{#await projectName()}
  <p>Opening project…</p>
{:then name}
  <p>Project <strong>{name}</strong></p>
{:catch}
  <p role="alert">Couldn’t load the project. Check that Steersman is running and reload.</p>
{/await}

<style>
  :global(body) {
    color-scheme: light dark;
    background: Canvas;
    color: CanvasText;
    font: 1rem/1.5 system-ui, sans-serif;
    margin: clamp(2rem, 8vw, 8rem);
    overflow-wrap: anywhere;
  }
</style>
