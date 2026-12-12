import { ContractFailure, read } from './api'
import type { components } from './schema'
import * as valid from './validators.cjs'

type Schema = components['schemas']
export type Station = Schema['IntakeStation']
export type StationJob = Schema['IntakeStationJob']
export type DeviceRequest = Schema['IntakeStationDeviceJob'] | Schema['IntakeStationSampleJob']
export type CameraEvidence = Schema['IntakeStationCameraEvidence']
export type ScaleEvidence = Schema['IntakeStationScaleEvidence']
export type TareEvidence = Schema['IntakeStationTareEvidence']
export type IntakeConfirmation = Schema['IntakeDeliveryConfirmation']
export type IntakeLabelIntent = Schema['IntakeLabelIntent']
export type StationContext = { workspaceId: string; csrf: string }
export type LabelMode = NonNullable<StationJob['mode']>
const stations = 'intake-stations'
const receiving = 'receiving/intake'
const scope = (workspaceId: string) => ({ headers: { 'X-Workspace-Id': workspaceId } })
const scaleDiagnostics = { 'X-BrickVault-Scale-Diagnostics': '1' }
const write = (context: StationContext, body?: object) => ({
  method: 'POST',
  headers: {
    'X-Workspace-Id': context.workspaceId, 'X-CSRF-Token': context.csrf,
    ...(body ? { 'Content-Type': 'application/json' } : {})
  },
  body: body === undefined ? undefined : JSON.stringify(body)
})
const stationPath = (id: string) => stations + '/' + encodeURIComponent(id)
const jobPath = (id: string, job: string) => stationPath(id) + '/jobs/' + encodeURIComponent(job)
const stationList = (value: unknown): value is { stations: Station[] } =>
  !!value && typeof value === 'object' && 'stations' in value && Array.isArray(value.stations) && value.stations.every(valid.IntakeStation)

export async function openStations(workspaceId: string) {
  return (await read(stations, stationList, scope(workspaceId))).stations
}
export const createStation = (context: StationContext, name: string) =>
  read(stations, valid.IntakeStationEnrollment, write(context, { name }))
export const revokeStation = (context: StationContext, id: string) =>
  read(stationPath(id) + '/revoke', valid.IntakeStation, write(context))

export async function queueDevice(context: StationContext, station: string, request: DeviceRequest) {
  const options = write(context, request)
  const job = await read(stationPath(station) + '/jobs', valid.IntakeStationJob,
    { ...options, headers: { ...options.headers, ...scaleDiagnostics } })
  if (job.stationId !== station || job.draftId !== request.draftId || job.kind !== request.kind ||
      (request.kind === 'scale_sample' && job.tareJobId !== request.tareJobId)) throw new ContractFailure()
  return job
}
export async function getJob(workspaceId: string, station: string, jobId: string) {
  const job = await read(jobPath(station, jobId), valid.IntakeStationJob,
    { headers: { ...scope(workspaceId).headers, ...scaleDiagnostics } })
  if (job.stationId !== station || job.id !== jobId) throw new ContractFailure()
  return job
}

export async function queueLabel(context: StationContext, station: string, request: Schema['IntakeStationLabelJob']) {
  const job = await read(stationPath(station) + '/jobs', valid.IntakeStationJob, write(context, request))
  if (job.stationId !== station || job.receiptId !== request.receiptId || job.kind !== 'minifig_label') throw new ContractFailure()
  return job
}
export async function stationJobs(workspaceId: string, station: string) {
  const { jobs } = await read(stationPath(station) + '/jobs', valid.IntakeStationJobs, scope(workspaceId))
  if (jobs.some(job => job.stationId !== station)) throw new ContractFailure()
  return jobs
}
export async function receiptJobs(workspaceId: string, receiptId: string) {
  const { jobs } = await read(stations + '/jobs?receiptId=' + encodeURIComponent(receiptId), valid.IntakeStationJobs, scope(workspaceId))
  if (jobs.some(job => job.receiptId !== receiptId || job.kind !== 'minifig_label')) throw new ContractFailure()
  return jobs
}
export const releaseLabel = (context: StationContext, job: StationJob) =>
  read(jobPath(job.stationId, job.id) + '/release', valid.IntakeStationJob, write(context, { confirmedMedia: '2.25x1.25-inch' }))
export const cancelLabel = (context: StationContext, job: StationJob) =>
  read(jobPath(job.stationId, job.id) + '/cancel', valid.IntakeStationJob, write(context))
export const reviewLabel = (context: StationContext, job: StationJob, outcome: Schema['IntakeStationReview']['outcome'], note: string) =>
  read(jobPath(job.stationId, job.id) + '/review', valid.IntakeStationJob, write(context, { outcome, note }))
export const labelMedia = '2.25x1.25-inch' as const
export async function resumeSavedLabel(context: StationContext, delivery: string, confirmedMedia?: typeof labelMedia) {
  const job = await read(receiving + '/receipts/' + encodeURIComponent(delivery) + '/label', valid.IntakeStationJob,
    write(context, { confirmedMedia }))
  if (job.kind !== 'minifig_label' || job.receiptId !== delivery) throw new ContractFailure()
  return job
}
export const reassignSavedLabel = (context: StationContext, delivery: string, expectedJobId: string, stationId: string) =>
  read(receiving + '/receipts/' + encodeURIComponent(delivery) + '/label-reassignment', valid.IntakeLabelReadback,
    write(context, { expectedJobId, stationId, confirmedNoSubmission: true }))

export async function unitWeight(workspaceId: string, catalogId: string) {
  const result = await read(receiving + '/weights/' + encodeURIComponent(catalogId), valid.IntakeWeightReadback, scope(workspaceId))
  if (result.catalogId !== catalogId || (result.weight && result.weight.catalogRevision !== result.catalogRevision)) throw new ContractFailure()
  return result
}
export const recordWeight = (context: StationContext, request: Schema['IntakeWeightCommand']) =>
  read(receiving + '/weights', valid.IntakeWeightReceipt, write(context, request))
export async function receiptEvidence(workspaceId: string, deliveryId: string) {
  const result = await read(receiving + '/receipts/' + encodeURIComponent(deliveryId), valid.IntakeReceiptReadback, scope(workspaceId))
  if (result.deliveryId !== deliveryId) throw new ContractFailure()
  return result
}

export const stationStates: Record<Station['state'], string> = {
  pairing: 'Awaiting pairing', pairing_expired: 'Pairing code expired', offline: 'Offline', online: 'Online',
  revoked: 'Revoked', recovery_required: 'Pair again after recovery'
}
export const jobStates: Record<string, string> = {
  held: 'Held for the print queue', queued: 'Queued at station', dispatched: 'In progress', succeeded: 'Completed',
  failed_before_effect: 'Failed before device action', uncertain: 'Outcome unconfirmed', submitted: 'Submitted to printer',
  confirmed_printed: 'Printed output confirmed', confirmed_not_printed: 'No output confirmed', cancelled: 'Canceled'
}
