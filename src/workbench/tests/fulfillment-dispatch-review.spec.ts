import { expect } from '@playwright/test'
import { signIn } from './bin-fixture'
import { test } from './trusted'

test('approves the collected amendment using the current complete handoff manifest', async ({page}) => {
  await page.goto('/#fulfillment/71060/shipping')
  await signIn(page)
  const dispatch=page.getByRole('region',{name:'Marketplace dispatch'})
  const approve=dispatch.getByRole('button',{name:'Approve the handed-off parcels against the revised order'})
  await expect(approve).toBeVisible()
  await expect(dispatch.getByRole('button',{name:'Authorize this step again'})).toHaveCount(0)
  await dispatch.getByLabel('Reason for this status decision').fill('Verified both handoffs against the collected destination amendment')
  await approve.click()
  await dispatch.getByText('Dispatch history',{exact:true}).click()
  await expect(dispatch).toContainText('operator approved order revision 5')
  await expect(dispatch).toContainText('operator approved order revision 4')
})
