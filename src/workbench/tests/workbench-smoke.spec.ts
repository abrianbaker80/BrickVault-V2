import { expect } from '@playwright/test'
import { signIn } from './bin-fixture'
import { test } from './trusted'

test('starts Workbench and loads the authenticated workspace', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Operator sign-in' })).toBeVisible()
  await signIn(page)
  await expect(page.getByRole('button', { name: 'New catalog item' })).toBeVisible()
  const workspace = await page.request.get('/api/v1/workspace')
  expect(workspace.ok()).toBe(true)
  expect(await workspace.json()).toMatchObject({ catalog: [], locations: [] })
})
