export const figureGrades = {
  new: ['New: Never Assembled', 'New: Assembled'],
  used: ['Used: Excellent', 'Used: Good', 'Used: Fair', 'Used: Poor']
} as const

export type StockNotes = {
  grade: (typeof figureGrades)[keyof typeof figureGrades][number] | null
  buyerNote: string
  privateNote: string
}

export function buyerDescription(notes?: StockNotes): string {
  return notes ? [notes.grade, notes.buyerNote].filter(Boolean).join(' - ') : ''
}

export function stockNotesIssue(notes: StockNotes, figure: boolean): string {
  for (const [label, value] of [['buyer-visible', notes.buyerNote], ['private', notes.privateNote]]) {
    if (value.length > 512) return 'Shorten the ' + label + ' note to 512 characters or fewer.'
    if (/[\u0000-\u0009\u000b-\u001f\u007f-\u009f]/.test(value))
      return 'Remove tabs and control characters from the ' + label + ' note. Line breaks are allowed.'
  }
  if (figure && [...figureGrades.new, ...figureGrades.used].some(grade =>
    notes.buyerNote === grade || notes.buyerNote.startsWith(grade + ' - ')))
    return 'Remove the grade from the buyer-visible note and choose it under Minifigure grade.'
  return ''
}
