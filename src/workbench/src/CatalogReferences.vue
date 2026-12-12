<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ApiFailure, InvalidCommand, explain, type Catalog } from './api'
import { catalogPixels } from './catalogRaster'
import CatalogThumbnail from './CatalogThumbnail.vue'
import { getReferenceImage, matchesReference, saveReference, sourceLabel, type Color, type ReferenceCommand,
  type ReferenceContext, type ReferenceImage } from './catalogVisuals'

const props = defineProps<{
  item: Catalog; context: ReferenceContext; enabled: boolean; color?: Color; colorsReady: boolean
  refreshColor: (item: Catalog) => Promise<Color | undefined>
}>()
const emit = defineEmits<{ failure: [unknown] }>()
const image = shallowRef<ReferenceImage>()
const imageError = ref(''), notice = ref('')
const modal = ref<HTMLDialogElement>()
const upload = ref<HTMLInputElement>()
const mode = ref<'color' | 'image'>('image')
const colorMode = computed(() => mode.value === 'color')
const current = computed(() => colorMode.value ? props.color : image.value)
const hasReference = computed(() => Boolean(colorMode.value ? props.color?.name : image.value?.pixels))
const title = computed(() => colorMode.value ? 'Color reference' : 'Reference image')
const version = ref(0), name = ref(''), rgb = ref(''), pixels = ref('')
const source = ref(''), license = ref<ReferenceCommand['license'] | ''>('')
const removing = ref(false), preparing = ref(false), saving = ref(false)
const pending = shallowRef<ReferenceCommand>()
const error = ref('')
const busy = computed(() => saving.value || preparing.value)
const swatch = computed(() => /^#[0-9A-F]{6}$/.test(rgb.value.trim().toUpperCase()) ? rgb.value.trim().toUpperCase() : null)
const invalidText = computed(() => /\p{Cc}/u.test(source.value) || (colorMode.value && /\p{Cc}/u.test(name.value)))
const valid = computed(() => !invalidText.value && source.value.trim() && license.value && (colorMode.value ?
  name.value.trim() && (!rgb.value.trim() || swatch.value) : pixels.value))
let live = true
let request = 0

async function loadImage() {
  const sequence = ++request
  imageError.value = ''
  try {
    const result = await getReferenceImage(props.context.workspaceId, props.item)
    if (sequence === request) return image.value = result
  } catch (reason) {
    if (sequence !== request) return
    image.value = undefined
    imageError.value = explain(reason)
    emit('failure', reason)
  }
}
// The parent keys this component by the exact catalog revision and workspace.
watch(() => props.context, () => {
  image.value = undefined
  void loadImage()
}, { immediate: true })
onBeforeUnmount(() => {
  live = false
  ++request
  modal.value?.close()
})

function edit(kind: typeof mode.value) {
  mode.value = kind
  version.value = current.value?.version ?? 0
  name.value = props.color?.name ?? ''
  rgb.value = props.color?.rgb ?? ''
  pixels.value = image.value?.pixels ?? ''
  source.value = hasReference.value ? current.value?.source ?? '' : ''
  license.value = ''
  removing.value = false
  pending.value = undefined
  error.value = notice.value = ''
  if (upload.value) upload.value.value = ''
  modal.value?.showModal()
}

async function chooseImage(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  preparing.value = true
  pixels.value = error.value = ''
  try {
    pixels.value = await catalogPixels(file)
  } catch (reason) {
    input.value = ''
    error.value = reason instanceof Error ? reason.message : 'Choose a readable PNG or JPEG.'
  } finally {
    preparing.value = false
  }
}

function command(): ReferenceCommand | undefined {
  const rights = removing.value ? current.value?.license : license.value
  const credit = removing.value ? current.value?.source : source.value.trim()
  if (!rights || !credit || (removing.value ? !hasReference.value : !valid.value)) return
  const common = { catalogId: props.item.id, catalogRevision: props.item.revision, commandId: crypto.randomUUID(),
    expectedVersion: version.value, source: credit, license: rights }
  return colorMode.value
    ? { ...common, name: removing.value ? null : name.value.trim(), rgb: removing.value ? null : swatch.value }
    : { ...common, pixels: removing.value ? null : pixels.value }
}

async function submit() {
  if (!props.enabled || busy.value) return
  const body = pending.value ?? command()
  if (!body) return
  saving.value = true
  error.value = ''
  try {
    // A retry uses the original command, including the version the operator reviewed.
    try {
      await saveReference(props.context, props.item, body)
    } catch (reason) {
      if (!live) return
      if (reason instanceof InvalidCommand) {
        error.value = reason.message
        return
      }
      emit('failure', reason)
      if (reason instanceof ApiFailure && reason.detail?.code === 'catalog_visual_identity_changed') {
        notice.value = 'The catalog item changed. Refresh the catalog and review the variant before editing.'
        modal.value?.close()
        return
      }
      if (reason instanceof ApiFailure && reason.status < 500 && reason.status !== 409) {
        error.value = explain(reason)
        return
      }
    }
    if (!live) return
    pending.value = body
    // A lost reply, concurrent edit or replay must be resolved against the current record.
    const latest = colorMode.value ? await props.refreshColor(props.item) : await loadImage()
    if (!live) return
    if (latest && matchesReference(latest, body)) {
      notice.value = title.value + (removing.value ? ' removed.' : ' saved.')
    } else if (latest && latest.version > body.expectedVersion) {
      notice.value = 'Another edit changed this reference. Review the latest version before editing again.'
    } else {
      error.value = 'Save unconfirmed. Retry the same save or close and refresh the catalog.'
      return
    }
    modal.value?.close()
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="references">
    <CatalogThumbnail v-if="image?.pixels" :pixels="image.pixels" :label="'Catalog image of ' + item.itemNumber + ' ' + item.name" />
    <div class="reference-actions">
      <button v-if="item.itemType === 'part' && item.colorState === 'known' && item.colorId !== null"
        type="button" :disabled="!enabled || !colorsReady" @click="edit('color')">{{ color?.name ? 'Edit color' : 'Name color' }}</button>
      <button v-if="!imageError" type="button" :disabled="!enabled || !image" @click="edit('image')">{{ image?.pixels ? 'View or edit image' : 'Add image' }}</button>
      <template v-else>
        <small role="status">Image unavailable. {{ imageError }}</small>
        <button type="button" @click="loadImage">Retry image</button>
      </template>
      <small v-if="notice" role="status">{{ notice }}</small>
    </div>
    <Teleport to="body">
      <dialog ref="modal" :aria-label="title" @cancel="busy && $event.preventDefault()">
        <form @submit.prevent="submit">
          <h2>{{ title }}</h2>
          <p><strong>{{ item.itemNumber }} · {{ item.name }}</strong> {{ item.variant }} · {{ item.condition }} · {{ item.completeness }}</p>
          <p class="field-hint" v-if="colorMode">For every part with color ID {{ item.colorId }} in {{ sourceLabel(item) }}.</p>
          <p class="field-hint" v-else>Only for this variant in {{ sourceLabel(item) }}{{ item.colorId !== null ? ' · Color ID ' + item.colorId : '' }} · catalog revision {{ item.revision }}.</p>
          <p v-if="removing" role="alert">Remove this {{ title.toLowerCase() }}? Previous versions stay in the history.</p>
          <fieldset v-else :disabled="busy || !!pending">
            <template v-if="colorMode">
              <label>Catalog color name<input v-model="name" required maxlength="80" placeholder="As listed in the catalog"></label>
              <label>Swatch hex (optional)
                <span class="swatch-line"><input v-model="rgb" maxlength="7" placeholder="#336699" spellcheck="false">
                  <svg v-if="swatch" width="32" height="32" aria-hidden="true"><rect width="32" height="32" :fill="swatch" /></svg>
                </span>
              </label>
              <small v-if="rgb.trim() && !swatch">Use # and six hexadecimal digits.</small>
            </template>
            <template v-else>
              <CatalogThumbnail v-if="pixels" :pixels="pixels" label="Reference preview" />
              <label>Choose image<input ref="upload" type="file" accept="image/png,image/jpeg" @change="chooseImage"></label>
              <small>PNG or JPEG up to 8 MiB. Only the 160 × 160 preview is sent to BrickVault.</small>
            </template>
            <label>Reference source<input v-model="source" required maxlength="80" placeholder="Where this reference came from"></label>
            <small v-if="invalidText" role="alert">Remove tabs or control characters from the name and source.</small>
            <small v-if="hasReference">Recorded rights · {{ current?.license === 'operator-owned' ? 'Operator owned' : 'Used with permission' }}</small>
            <label>Usage rights<select v-model="license" required>
              <option disabled value="">Select rights</option><option value="operator-owned">I own it</option>
              <option value="permitted">I have permission to use it</option>
            </select></label>
          </fieldset>
          <p v-if="error" role="alert">{{ error }}</p>
          <div class="buttons">
            <button v-if="hasReference && !removing && !pending" type="button" :disabled="busy" @click="removing = true; error = ''">Remove…</button>
            <button type="button" :disabled="busy" @click="modal?.close()">{{ pending ? 'Close' : 'Cancel' }}</button>
            <button type="submit" class="primary" :disabled="busy || !enabled || (!pending && !removing && !valid)">
              {{ pending ? 'Retry same save' : removing ? 'Confirm removal' : colorMode ? 'Save color' : 'Save image' }}
            </button>
          </div>
        </form>
      </dialog>
    </Teleport>
  </div>
</template>

<style scoped>
.references,.reference-actions,.buttons,.swatch-line{display:flex;gap:.45rem;flex-wrap:wrap;align-items:center}
.references{margin-top:.45rem}
.references :deep(canvas){width:6rem;height:6rem;background:white;border-radius:.35rem;border:1px solid var(--line)}
.reference-actions{flex:1;min-width:min(100%,8rem)}
.reference-actions small{width:100%;overflow-wrap:anywhere}
form,fieldset,label{display:grid;gap:.6rem;min-width:0}
form{padding:1.1rem;overflow-wrap:anywhere}fieldset{padding:0;border:0;margin:0}
h2,p{margin:0}h2{font-size:1.1rem}
label{gap:.2rem;font-size:.875rem;font-weight:600}
input,select{width:100%;min-width:0;font-weight:400}
.swatch-line input{flex:1}.swatch-line svg{border:1px solid var(--line)}
.buttons{justify-content:flex-end;margin-top:.3rem}
[role=alert]{color:#843119}
</style>
