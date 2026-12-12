<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { buyerDescription, figureGrades, stockNotesIssue, type StockNotes } from './stockNotes'

const props = defineProps<{ figure: boolean; condition: 'new' | 'used'; saving: boolean }>()
const emit = defineEmits<{ change: [notes: StockNotes | undefined, issue: string] }>()
const grade = ref<StockNotes['grade']>(null)
const buyer = ref(''), privateNote = ref('')
const notes = computed<StockNotes>(() => ({
  grade: grade.value, buyerNote: buyer.value.trim(), privateNote: privateNote.value.trim()
}))
const preview = computed(() => buyerDescription(notes.value))
const issue = computed(() => stockNotesIssue(notes.value, props.figure))
watch(notes, value => {
  emit('change', value.grade || value.buyerNote || value.privateNote ? value : undefined, issue.value)
}, { flush: 'sync' })

const flaws = ['Cracked Torso', 'Side Cracks', 'Faded Print', 'Loose Hips', 'Cracked Heels', 'Bite Marks',
  'Faded Face', 'Missing Cape', 'Frayed Cape', 'Missing Accessory', 'Yellowing', 'Play Wear', 'Scratches']
const normalized = computed(() => notes.value.buyerNote.toLowerCase().replace(/\s+/g, ' '))
function included(flaw: string) {
  return normalized.value.includes(flaw.toLowerCase())
}
function appendFlaw(flaw: string) {
  if (!included(flaw)) buyer.value = [notes.value.buyerNote, flaw].filter(Boolean).join(', ')
}
</script>

<template>
  <div class="stock-notes">
    <div v-if="figure" role="group" aria-label="Minifigure grade" class="chips">
      <strong>Minifigure grade <small>(optional)</small></strong>
      <button v-for="choice in figureGrades[condition]" :key="choice" type="button"
        :aria-pressed="grade === choice" :disabled="saving"
        @click="grade = grade === choice ? null : choice">{{ choice.split(': ')[1] }}</button>
    </div>
    <details>
      <summary>Condition notes</summary>
      <div class="editor">
        <small>Use up to 512 characters per note. These details apply to every piece in this entry.</small>
        <label>Buyer-visible note
          <textarea v-model="buyer" rows="2" autocomplete="off" :disabled="saving" placeholder="Describe the condition buyers can expect"></textarea>
        </label>
        <div v-if="figure && condition === 'used'" class="chips" role="group" aria-label="Add flaws to buyer note">
          <small>Add flaws to the buyer-visible note</small>
          <button v-for="flaw in flaws" :key="flaw" type="button" :disabled="saving || included(flaw)"
            @click="appendFlaw(flaw)">{{ flaw }}</button>
        </div>
        <label>Private note
          <textarea v-model="privateNote" rows="2" autocomplete="off" :disabled="saving" placeholder="For your records only"></textarea>
        </label>
      </div>
    </details>
    <small v-if="notes.privateNote" class="has-private">Private note included</small>
    <p v-if="issue" role="alert" class="warning">{{ issue }}</p>
    <div v-if="preview && !issue" role="group" aria-label="Buyer preview" class="preview">
      <strong>Buyer preview</strong>
      <p>{{ preview }}</p>
    </div>
  </div>
</template>

<style scoped>
.stock-notes,.editor,.editor label{display:grid;gap:.45rem;min-width:0}
summary{cursor:pointer;font-weight:600;padding:.2rem 0}
.editor{margin-top:.45rem;gap:.65rem}
.editor label{gap:.2rem}
textarea{min-width:0;width:100%;resize:vertical;border:1px solid var(--line);border-radius:6px;padding:.4rem .55rem;
  font:inherit;color:inherit;background:var(--surface)}
.chips{display:flex;flex-wrap:wrap;align-items:center;gap:.35rem}
.chips>small{width:100%}
small{color:var(--muted);font-weight:500}
.chips button{padding:.35rem .6rem}
.chips button[aria-pressed=true]{border-color:#286448;color:#173d2b;background:#eaf5ed}
.preview{padding:.45rem .65rem;background:var(--soft);border-radius:.35rem}
.preview p{white-space:pre-wrap;overflow-wrap:anywhere}
details[open]+.has-private{display:none}
</style>
