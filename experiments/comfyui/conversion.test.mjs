import assert from 'node:assert/strict'
import { readFile, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import test from 'node:test'
import { chromium } from 'playwright-core'

const root = 'node_modules/.comfyui/comfyui_frontend_package/static'
const origin = 'http://localhost'
test('export saved workflow with the ComfyUI frontend', async t => {
  for (const name of ['scaled', 'bypass']) {
    await rm(`node_modules/.comfyui/${name}.json`, { force: true })
  }
  assert.ok(process.env.CHROMIUM, 'Set CHROMIUM to a Chromium executable')
  const workflow = JSON.parse(await readFile('workflow.json'))
  const responses = {
    '/api/object_info': JSON.parse(await readFile('object_info.json')),
    '/api/users': { storage: 'server', migrated: true },
    '/api/settings': {},
    '/api/features': {},
    '/api/system_stats': { system: { argv: [], comfyui_version: '0.49.0' }, devices: [] },
    '/api/extensions': [],
  }

  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM })
  t.after(() => browser.close())
  const page = await browser.newPage({ serviceWorkers: 'block' })
  await page.routeWebSocket('**/*', () => {})
  await page.route('**/*', async route => {
    const url = new URL(route.request().url())
    if (url.origin !== origin) return route.abort()
    const path = url.pathname
    if (path.startsWith('/api/')) {
      return route.fulfill({ json: responses[path] ?? [] })
    }
    return route.fulfill({ path: join(root, path === '/' ? 'index.html' : path) })
      .catch(() => route.fulfill({status:404}))
  })
  await page.goto(origin)
  // Startup can still replace the graph after window.app becomes available.
  await page.waitForFunction(() => window.app?.graph && !window.app.extensionManager.spinner)

  const source = {
    class_type: 'EmptyImage',
    inputs: { width: 320, height: 240, batch_size: 2, color: 16711680 }
  }
  const resize = {
    class_type: 'ImageScale',
    inputs: {
      image: ['2', 0], upscale_method: 'area', width: 160, height: 120, crop: 'center'
    }
  }
  const preview = id => ({ class_type: 'PreviewImage', inputs: { images: [id, 0] } })

  async function check(name, data, expected) {
    const output = await page.evaluate(async workflow => {
      const app = window.app
      await app.loadGraphData(workflow)
      return (await app.graphToPrompt()).output
    }, data)
    const nodes = Object.fromEntries(
      Object.entries(output).map(([id, { class_type, inputs }]) => [id, { class_type, inputs }])
    )
    assert.deepEqual(nodes, expected, name)
    await writeFile(`node_modules/.comfyui/${name}.json`, JSON.stringify(output, null, 2))
  }

  await check('scaled', workflow, { 2: source, 7: resize, 9: preview('7') })
  const bypass = structuredClone(workflow)
  bypass.nodes.find(node => node.id === 7).mode = 4
  await check('bypass', bypass, { 2: source, 9: preview('2') })
})
