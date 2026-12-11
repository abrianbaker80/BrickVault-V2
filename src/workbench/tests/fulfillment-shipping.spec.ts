import { chromium, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { writeFile } from 'node:fs/promises'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

test('reprints both paper sizes, verifies the carrier label and confirms an existing purchase', async ({ page }, info) => {
  test.setTimeout(120_000)
  await page.goto('/#fulfillment/71060/shipping')
  await signIn(page)
  const docs = page.getByRole('region',{name:'Issued documents'})
  const postage = page.getByRole('region',{name:'Postage and tracking'})
  const slip = (format:string) => docs.getByRole('listitem').filter({hasText:'Packing slip · '+format})
  await expect(slip('A4')).toHaveCount(1)
  await expect(slip('Letter')).toHaveCount(1)
  const printer = await chromium.launch()
  try {
    for (const media of ['A4','Letter']) {
      const [popup] = await Promise.all([
        page.waitForEvent('popup'),
        slip(media).getByRole('button',{name:'Open printable document'}).click()
      ])
      await popup.waitForURL('**/print?workspaceId=*')
      const response = await page.request.get(popup.url())
      expect(response.status()).toBe(200)
      await popup.close()
      const printable = await printer.newPage()
      await printable.setContent(await response.text())
      const path = info.outputPath('packing-' + media + '.pdf')
      await printable.pdf({path,preferCSSPageSize:true})
      const options = {windowsHide:true,encoding:'utf8' as const}
      const details = execFileSync('pdfinfo',[path],options)
      const dimensions = /Page size:\s+([.\d]+) x ([.\d]+) pts/.exec(details)
      expect(dimensions).toBeTruthy()
      const [width,height] = media === 'A4' ? [595,842] : [612,792]
      expect(Math.abs(Number(dimensions![1]) - width)).toBeLessThan(2)
      expect(Math.abs(Number(dimensions![2]) - height)).toBeLessThan(2)
      const content = execFileSync('pdftotext',['-layout',path,'-'],options)
      for (const value of ['Packing slip','71060','TRAIN-1','Training Recipient','LAB-TRAIN-49','Quantity'])
        expect(content).toContain(value)
      await printable.close()
    }
  } finally { await printer.close() }
  const [response, download] = await Promise.all([
    page.waitForResponse(result => new URL(result.url()).pathname.endsWith('/label')),
    page.waitForEvent('download'),
    docs.getByRole('button',{name:'Download carrier label',exact:true}).click()
  ])
  expect(await download.failure()).toBeNull()
  expect((await response.body()).subarray(0,5).toString()).toBe('%PDF-')
  const record = postage.getByRole('combobox',{name:'Postage record'})
  await record.selectOption('')
  const carrier = postage.getByRole('textbox',{name:'Carrier',exact:true})
  await carrier.fill('Unsaved training purchase')
  await docs.getByRole('button',{name:'Earlier documents'}).click()
  await expect(docs.getByRole('button',{name:'Earlier documents'})).toHaveCount(0)
  await expect(record).toHaveValue('')
  await expect(carrier).toHaveValue('Unsaved training purchase')
  const refreshed=page.waitForResponse(res => res.url().endsWith('/71060/shipping') && res.request().method()==='GET')
  await page.getByRole('button',{name:'Refresh',exact:true}).first().click()
  await refreshed
  await expect(carrier).toBeEnabled()
  await expect(carrier).toHaveValue('Unsaved training purchase')
  await record.selectOption({index:1})
  await postage.getByRole('checkbox').check()
  await postage.getByRole('button',{name:'Confirm existing postage'}).click()
  await expect(docs.getByRole('listitem').filter({hasText:'Postage record'})).toHaveCount(2)
  const workspaceId = new URL(response.url()).searchParams.get('workspaceId')!
  const ledger = await (await page.request.get('/api/v1/fulfillment/orders/71060/shipping',{headers:{'X-Workspace-Id':workspaceId}})).json()
  const evidence = ledger.documents.filter((d:{postageId:string|null}) => d.postageId)
  expect(new Set(evidence.map((d:{postageId:string}) => d.postageId)).size).toBe(1)
  await page.reload()
  await expect(docs.getByRole('group',{name:'Carrier label PDF'})).toHaveCount(2)
  await page.screenshot({path:info.outputPath('shipping-desktop.png'),fullPage:false})
  await page.setViewportSize({width:390,height:844})
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({path:info.outputPath('shipping-mobile.png'),fullPage:false})
  await page.getByText('Record a refund decision',{exact:true}).click()
  const refunds=page.getByRole('region',{name:'Refund evidence'})
  const decision=refunds.getByRole('combobox',{name:'Decision',exact:true})
  await decision.selectOption('no-refund')
  await refunds.getByLabel('Decision evidence').fill('Draft considered against first accepted revision')
  await writeFile(process.env.BV_FULFILLMENT_DRAFT_MARKER!,'ready',{flag:'wx'})
  await expect.poll(async () => (await (await page.request.get('/api/v1/fulfillment/orders/71060/shipping',
    {headers:{'X-Workspace-Id':workspaceId}})).json()).revision,{timeout:65_000}).toBe(2)
  await page.getByRole('button',{name:'Refresh',exact:true}).first().click()
  await expect(refunds.getByLabel('Decision evidence')).toHaveValue('')
  await expect(decision).toHaveValue('review')
  await expect(refunds).toContainText('No refund decision recorded.')
})
