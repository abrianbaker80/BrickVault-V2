import { defineConfig } from '@playwright/test'
import { randomUUID } from 'node:crypto'

const origin = new URL(process.env.BV_PUBLIC_ORIGIN || 'https://localhost:49420')
if (origin.protocol !== 'https:' || !['localhost', '127.0.0.1', '[::1]'].includes(origin.hostname))
  throw new Error('Workbench browser tests require an isolated loopback HTTPS origin.')
if (!process.env.BV_OWNER_PASSWORD) throw new Error('Set BV_OWNER_PASSWORD for the isolated gateway.')

if (!process.env.BV_LAB_CA || !process.env.NODE_EXTRA_CA_CERTS)
  throw new Error('Set BV_LAB_CA and NODE_EXTRA_CA_CERTS to the private instance CA before starting Playwright.')
// A concurrent verifier owns a different suite output directory, even in the same checkout.
process.env.BV_BROWSER_RUN_ID ??= randomUUID()
if (!/^[a-f0-9-]{36}$/.test(process.env.BV_BROWSER_RUN_ID)) throw new Error('Invalid browser run ID.')

const setStockTests = /(?:invoice-components|offer-target-preview|part-out|set-list|set-count-guards|set-review|component-guide|set-resale|pooled-offers|pooled-offer-confirmation|set-contents-inspection|set-contents-transfer)\.spec\.ts$/
const observationTests = /market-observations\.spec\.ts$/
const orderDiscoveryTests = /order-discovery\.spec\.ts$/
const reconciliationTests = /inventory-reconciliation\.spec\.ts$/
const publicationTests = /publication\.spec\.ts$/
const orderRevisionTests = /order-revisions\.spec\.ts$/
const lotOwnershipTests = /lot-ownership\.spec\.ts$/
const setLotReadbackTests = /set-lot-readback\.spec\.ts$/
const customerDemandHistoryTests = /customer-demand-history\.spec\.ts$/
const customerDemandTests = /customer-demand\.spec\.ts$/
const fulfillmentOrders = /(?:fulfillment-orders|finished-handoff)\.spec\.ts$/
const openingRecounts = /opening-recounts\.spec\.ts$/
const openingCounts = /opening-counts\.spec\.ts$/
const projectReservations = /opening-reservations-project\.spec\.ts$/
const openingFinished = /opening-finished\.spec\.ts$/
const openingPersonal = /opening-personal\.spec\.ts$/
const openingLinks = /opening-links\.spec\.ts$/
const openingBins = /(?:opening-bins|opening-inventory)\.spec\.ts$/
const openingPicks = /opening-picks\.spec\.ts$/
const openingReservations = /opening-reservations\.spec\.ts$/
const openingFreeze = /opening-freeze\.spec\.ts$/
const openingShipping = /opening-shipping\.spec\.ts$/
const fulfillmentCustody = /fulfillment-custody\.spec\.ts$/
const fulfillmentShipping = /fulfillment-shipping\.spec\.ts$/
const workstation = /workstation\.spec\.ts$/
const fulfillmentDispatch = /fulfillment-dispatch-review\.spec\.ts$/
const fulfillmentDispatchComplete = /fulfillment-dispatch-complete\.spec\.ts$/
const pricingTests = /pricing\.spec\.ts$/
const openingFinancials = /opening-financials\.spec\.ts$/
const financialTests = /(?:^|[\\/])financials\.spec\.ts$/
const intakeReceiving = /intake-receiving\.spec\.ts$/
const addPartWorkbench = /(?:add-part-workbench|item-cost)\.spec\.ts$/
const addPartCamera = /add-part-(?:camera|preview)\.spec\.ts$/
const catalogVisuals = /catalog-visuals\.spec\.ts$/
const binLocks = /bin-locks\.spec\.ts$/
const figureRepairs = /figure-repairs\.spec\.ts$/
const stockNotes = /(?:stock-notes|add-part-notes)\.spec\.ts$/
const exportTests = /management-exports\.spec\.ts$/
const smokeTests = /workbench-smoke\.spec\.ts$/

export default defineConfig({
  testDir: './tests',
  outputDir: './test-results/' + process.env.BV_BROWSER_RUN_ID,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 45_000,
  reporter: 'list',
  projects: process.env.BV_WORKBENCH_SMOKE === '1' ? [{ name: 'smoke', testMatch: smokeTests }] : [
    { name: 'workbench', testIgnore: [pricingTests, financialTests, intakeReceiving, addPartWorkbench, addPartCamera, catalogVisuals, binLocks, stockNotes, figureRepairs, exportTests, fulfillmentOrders, fulfillmentCustody, openingBins, projectReservations, openingPersonal, openingFinished, openingLinks, openingCounts, openingRecounts, openingPicks, openingShipping, openingReservations, openingFreeze, openingFinancials, fulfillmentShipping, workstation, fulfillmentDispatch, fulfillmentDispatchComplete, setStockTests, observationTests, orderDiscoveryTests, orderRevisionTests, lotOwnershipTests, setLotReadbackTests, customerDemandTests, customerDemandHistoryTests, smokeTests, publicationTests, reconciliationTests] },
    { name: 'bin-locks', testMatch: binLocks },
    { name: 'figure-repairs', testMatch: figureRepairs },
    { name: 'stock-notes', testMatch: stockNotes },
    { name: 'catalog-visuals', testMatch: catalogVisuals },
    { name: 'add-part-camera', testMatch: addPartCamera },
    { name: 'add-part-workbench', testMatch: addPartWorkbench },
    { name: 'intake-receiving', testMatch: intakeReceiving },
    { name: 'pricing', testMatch: pricingTests },
    { name: 'financials', testMatch: financialTests },
    { name: 'opening-financials', testMatch: openingFinancials },
    { name: 'management-exports', testMatch: exportTests },
    { name: 'fulfillment-orders', testMatch: fulfillmentOrders },
    { name: 'fulfillment-custody', testMatch: fulfillmentCustody },
    { name: 'opening-bins', testMatch: openingBins },
    { name: 'opening-reservations-project', testMatch: projectReservations },
    { name: 'opening-finished', testMatch: openingFinished },
    { name: 'opening-personal', testMatch: openingPersonal },
    { name: 'opening-links', testMatch: openingLinks },
    { name: 'opening-counts', testMatch: openingCounts },
    { name: 'opening-recounts', testMatch: openingRecounts },
    { name: 'opening-picks', testMatch: openingPicks },
    { name: 'opening-shipping', testMatch: openingShipping },
    { name: 'opening-reservations', testMatch: openingReservations },
    { name: 'opening-freeze', testMatch: openingFreeze },
    { name: 'fulfillment-shipping', testMatch: fulfillmentShipping },
    { name: 'workstation', testMatch: workstation },
    { name: 'fulfillment-dispatch-review', testMatch: fulfillmentDispatch },
    { name: 'fulfillment-dispatch-complete', testMatch: fulfillmentDispatchComplete },
    { name: 'publication', testMatch: publicationTests },
    { name: 'inventory-reconciliation', testMatch: reconciliationTests },
    { name: 'set-stock', testMatch: setStockTests, dependencies: ['workbench'] },
    { name: 'market-observations', testMatch: observationTests },
    { name: 'order-discovery', testMatch: orderDiscoveryTests },
    { name: 'order-revisions', testMatch: orderRevisionTests },
    { name: 'lot-ownership', testMatch: lotOwnershipTests },
    { name: 'set-lot-readback', testMatch: setLotReadbackTests },
    { name: 'customer-demand', testMatch: customerDemandTests },
    { name: 'customer-demand-history', testMatch: customerDemandHistoryTests }
  ],
  use: {
    baseURL: origin.origin,
    viewport: { width: 1440, height: 900 },
    browserName: 'firefox',
    trace: 'off',
    screenshot: 'off',
    video: 'off'
  }
})
