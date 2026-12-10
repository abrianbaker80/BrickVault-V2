import { expect } from '@playwright/test'
import { signIn } from './bin-fixture'
import { test } from './trusted'
import { addFinancialAmounts, displayFinancialAmount } from '../src/financialAmounts'

test('displays and sums exact decimal report amounts', () => {
  const total = addFinancialAmounts('9007199254740993.12000008', '-0.00000011')
  expect(displayFinancialAmount(total, 'USD')).toBe('USD 9,007,199,254,740,993.11999997')
  expect(addFinancialAmounts('-0.25', '0.25')).toBe('0.00')
  expect(displayFinancialAmount('0.0000', 'CAD')).toBe('CAD 0')
  expect(displayFinancialAmount(null, 'CAD')).toBe('Unknown')
})

test('reads financial evidence and saves an observed settlement in the signed-in Workbench', async ({ page }, info) => {
  await page.goto('/#financials')
  await signIn(page)
  const result = page.getByRole('table', { name: 'Realized financial totals by order and currency' })
  const order = result.getByRole('button', { name: 'Order 71180', exact: true }).first()
  await expect(order).toBeVisible()
  await expect(result.getByText('USD 71.44', { exact: true })).toBeVisible()
  await expect(result.getByText('CAD 7', { exact: true })).toBeVisible()
  await page.screenshot({path:info.outputPath('financials-orders-desktop.png')})
  await order.click()
  await expect(page.getByText('Mixed-bin FIFO receipt assignment', { exact: false }).first()).toBeVisible()

  await page.getByText('Record observed settlement for order 71180', { exact: true }).click()
  await page.getByLabel('Evidence type').selectOption('other-expense')
  await page.getByLabel('Currency', { exact: true }).fill('USD')
  await page.getByLabel('Observed amount').fill('0.5')
  await page.getByLabel('Statement reference').fill('FIN-BROWSER-EXPENSE')
  await page.getByLabel('Evidence', { exact: true }).fill('Fictional adjustment inspected in Workbench')
  const response = page.waitForResponse(response => response.url().endsWith('/financials/settlement') && response.status() === 200)
  await page.getByRole('button', { name: 'Save settlement evidence' }).click()
  await response
  const expense = page.getByRole('row')
    .filter({ has: page.getByText('FIN-BROWSER-EXPENSE', { exact: true }) })
    .filter({ has: page.getByText('realized', { exact: true }) })
  await expect(expense).toHaveCount(1)
  await expect(expense.getByRole('cell', { name: 'USD -0.5', exact: true })).toBeVisible()
  await expect(expense).toContainText('Fictional adjustment inspected in Workbench')
  await page.getByRole('button', { name: 'Orders', exact: true }).click()
  await expect(result.getByText('USD 70.94', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Purchases', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Assign supplier invoice costs' })).toBeVisible()
  async function enterAllocation(amount: string) {
    const components = page.getByLabel('Unassigned invoice component')
    await expect(components.locator('option').nth(1)).toContainText('Fictional supplier charge for separately marked receipts')
    await components.selectOption({ index: 1 })
    await page.getByLabel('Affected original receipt').selectOption({ label: 'Separately marked receipt · 2 units' })
    await page.getByLabel('Amount in USD', { exact: true }).fill(amount)
    await page.getByLabel('Allocation evidence').fill('Fictional carton invoice inspected in Workbench')
    await page.getByRole('button',{ name:'Assign to receipt' }).click()
  }
  const path = '**/api/v1/financials/invoice-allocations'
  let originalCommand = ''
  await page.route(path,async route => {
    originalCommand = route.request().postDataJSON().commandId
    const response = await route.fetch()
    expect(response.status()).toBe(200)
    await response.dispose()
    await route.abort('connectionreset')
  },{ times:1 })
  await enterAllocation('0.10')
  await expect(page.getByRole('button',{ name:'Check allocation receipt' })).toBeVisible()
  await expect(page.getByLabel('Unassigned invoice component')).toBeDisabled()
  await page.reload()
  await page.getByRole('button',{ name:'Purchases',exact:true }).click()
  const resolved = page.waitForResponse(response =>
    response.url().endsWith('/financials/invoice-allocations/' + originalCommand) && response.status()===200)
  await page.getByRole('button',{ name:'Check allocation receipt' }).click()
  await resolved
  await expect(page.getByRole('button',{ name:'Check allocation receipt' })).toHaveCount(0)
  await page.setViewportSize({ width: 460, height: 900 })
  await expect(page.getByRole('button', { name: 'Inventory', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Inventory', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Inventory basis and asking value' })).toBeVisible()
  await expect(page.getByText('Backed asking value estimate', { exact: false }).first()).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(460)
  await page.screenshot({path:info.outputPath('financials-inventory-mobile.png')})
})
