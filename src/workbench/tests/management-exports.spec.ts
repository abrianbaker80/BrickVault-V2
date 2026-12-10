import { expect } from '@playwright/test'
import { signIn } from './bin-fixture'
import { test } from './trusted'

test('downloads the selected stock scope and keeps both order dates explicit', async ({page}, info) => {
  await page.goto('/')
  await signIn(page)
  await page.getByRole('link',{name:'Data exports'}).click()
  await expect(page.getByRole('heading',{name:'Stock exports'})).toBeVisible()
  await page.screenshot({path:info.outputPath('exports-desktop.png')})
  await page.getByLabel('Stock records').selectOption('offer-backing')
  const file = page.waitForEvent('download')
  await page.getByRole('link',{name:'Download offer backing CSV'}).click()
  const downloaded = await file
  expect(downloaded.suggestedFilename()).toMatch(/^brickvault-offer-backing-\d{8}T\d{6}Z\.csv$/)
  expect(await downloaded.failure()).toBeNull()
  await page.getByLabel('From (UTC)').fill('2026-05-02')
  await page.getByLabel('Through (UTC)').fill('2026-05-01')
  await expect(page.getByRole('link',{name:'Download order financials CSV'})).toHaveCount(0)
  await page.getByLabel('Through (UTC)').fill('2026-05-02')
  await expect(page.getByRole('link',{name:'Download order financials CSV'})).toHaveAttribute('href',/from=2026-05-02&through=2026-05-02/)
  await page.getByLabel('Through (UTC)').fill('2027-05-03')
  await expect(page.getByRole('link',{name:'Download order financials CSV'})).toHaveCount(0)
  await page.getByLabel('Through (UTC)').fill('2026-05-02')
  await page.setViewportSize({width:390,height:844})
  await expect(page.getByLabel('Stock records')).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({path:info.outputPath('exports-mobile.png')})
})
