import { chromium, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { access, writeFile } from 'node:fs/promises'
import { signIn, audit } from './bin-fixture'
import { test } from './trusted'

test('reprints both paper sizes, verifies the carrier label and confirms an existing purchase', async ({ page }, info) => {
  test.setTimeout(180_000)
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
      const anchor = slip(media).getByRole('link',{name:'Open printable document'})
      const target = await anchor.getAttribute('href')
      expect(target).toBeTruthy()
      const response = await page.request.get(target!)
      expect(response.status()).toBe(200)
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
  const label = await docs.getByRole('link',{name:'Download carrier label'}).getAttribute('href')
  const response = await page.request.get(label!)
  expect((await response.body()).subarray(0,5).toString()).toBe('%PDF-')
  await postage.getByLabel('Postage record').selectOption({index:1})
  await postage.getByRole('checkbox').check()
  await postage.getByRole('button',{name:'Confirm existing postage'}).click()
  await expect(docs.getByRole('listitem').filter({hasText:'Postage record'})).toHaveCount(2)
  const workspaceId = new URL(label!,page.url()).searchParams.get('workspaceId')!
  const ledger = await (await page.request.get('/api/v1/fulfillment/orders/71060/shipping',{headers:{'X-Workspace-Id':workspaceId}})).json()
  const evidence = ledger.documents.filter((d:{postageId:string|null}) => d.postageId)
  expect(new Set(evidence.map((d:{postageId:string}) => d.postageId)).size).toBe(1)
  await page.reload()
  await expect(docs.getByRole('link',{name:'Download carrier label'})).toHaveCount(2)
  await page.screenshot({path:info.outputPath('shipping-desktop.png'),fullPage:true})
  await page.setViewportSize({width:390,height:844})
  await audit(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({path:info.outputPath('shipping-mobile.png'),fullPage:true})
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
  const marker = process.env.BV_FULFILLMENT_DRAFT_MARKER!
  await writeFile(marker.replace(/\.ready$/,'.checked'),'checked',{flag:'wx'})
  await expect.poll(() => access(marker.replace(/\.ready$/,'.approve')).then(()=>true,()=>false),{timeout:90_000}).toBe(true)
  await page.getByRole('button',{name:'Refresh',exact:true}).first().click()
  const dispatch=page.getByRole('region',{name:'Marketplace dispatch'})
  const approve=dispatch.getByRole('button',{name:'Approve the handed-off parcels against the revised order'})
  await expect(approve).toBeVisible()
  await expect(dispatch.getByRole('button',{name:'Authorize this step again'})).toHaveCount(0)
  await dispatch.getByLabel('Reason for this status decision').fill('Verified handed-off parcels against order revision three')
  await approve.click()
  await dispatch.getByText('Dispatch history',{exact:true}).click()
  await expect(dispatch).toContainText('operator approved order revision 3')
  await expect(dispatch).toContainText('operator approved order revision 2')
})
