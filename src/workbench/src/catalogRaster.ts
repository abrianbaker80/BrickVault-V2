export const thumbnailSize = 160
const maxBytes = 8 * 1024 * 1024
const invalid = 'Choose a complete JPG or PNG image. Animated images are unsupported.'

function dimensions(width: number, height: number) {
  if (!width || !height) throw new Error(invalid)
  if (width > 8192 || height > 8192 || width * height > 24_000_000)
    throw new Error('Choose an image up to 24 megapixels and 8,192 pixels per side.')
  return { width, height }
}

// Native decoders can display partial images. Check the container and bound
// the frame dimensions before asking the browser to allocate a bitmap.
const crcTable = Uint32Array.from({ length: 256 }, (_, value) => {
  for (let bit = 0; bit < 8; bit++) value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0)
  return value
})
function pngFrame(view: DataView) {
  const frame = dimensions(view.getUint32(16), view.getUint32(20))
  let data = false
  for (let offset = 8; offset + 12 <= view.byteLength;) {
    const length = view.getUint32(offset)
    const type = view.getUint32(offset + 4)
    const end = offset + 8 + length
    if (end + 4 > view.byteLength) break
    if (offset === 8 ? type !== 0x49484452 || length !== 13 : type === 0x49484452) break // IHDR
    if (type === 0x6163544c) break // acTL
    let crc = 0xffffffff
    for (let i = offset + 4; i < end; i++) crc = (crc >>> 8) ^ crcTable[(crc ^ view.getUint8(i)) & 255]
    if ((~crc >>> 0) !== view.getUint32(end)) break
    if (type === 0x49444154 && length) data = true // IDAT
    if (type === 0x49454e44) { // IEND
      if (data && !length && end + 4 === view.byteLength) return frame
      break
    }
    offset = end + 4
  }
  throw new Error(invalid)
}

function jpegFrame(view: DataView) {
  let frame: ReturnType<typeof dimensions> | undefined
  let scan = false
  let offset = 2
  while (offset + 2 <= view.byteLength) {
    if (view.getUint8(offset++) !== 0xff) break
    while (offset < view.byteLength && view.getUint8(offset) === 0xff) offset++
    if (offset >= view.byteLength) break
    const marker = view.getUint8(offset++)
    if (marker === 0xd9 && scan && frame && offset === view.byteLength) return frame
    if (offset + 2 > view.byteLength || marker === 0 || (marker >= 0xd0 && marker <= 0xd9)) break
    const length = view.getUint16(offset)
    if (length < 2 || offset + length > view.byteLength) break
    if (marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4) {
      if (frame || marker > 0xc2 || length < 11 || length !== 8 + 3 * view.getUint8(offset + 7)) break
      frame = dimensions(view.getUint16(offset + 5), view.getUint16(offset + 3))
    }
    offset += length
    if (marker !== 0xda) continue
    if (!frame || length < 8 || length !== 6 + 2 * view.getUint8(offset - length + 2)) break
    // Skip compressed data, including stuffed FF bytes and restart markers.
    const start = offset
    while (offset + 1 < view.byteLength) {
      if (view.getUint8(offset) !== 0xff) { offset++; continue }
      if (view.getUint8(offset + 1) === 0) { offset += 2; continue }
      // A marker can have FF fill bytes. Only restart markers stay in this scan.
      let code = offset + 1
      while (code < view.byteLength && view.getUint8(code) === 0xff) code++
      if (code === view.byteLength || view.getUint8(code) < 0xd0 || view.getUint8(code) > 0xd7) break
      offset = code + 1
    }
    if (offset === start) break
    scan = true
  }
  throw new Error(invalid)
}

export async function catalogPixels(file: File): Promise<string> {
  if (file.size > maxBytes) throw new Error('Choose an image no larger than 8 MiB.')
  if (file.size < 24) throw new Error(invalid)
  const bytes = await file.arrayBuffer().catch(() => {
    throw new Error('Could not read the image. Choose a file available on this computer.')
  })
  const view = new DataView(bytes)
  const png = view.getUint32(0) === 0x89504e47 && view.getUint32(4) === 0x0d0a1a0a
  if (!png && view.getUint16(0) !== 0xffd8) throw new Error(invalid)
  const frame = png ? pngFrame(view) : jpegFrame(view)
  const image = new Blob([bytes], { type: png ? 'image/png' : 'image/jpeg' })
  const bitmap = await createImageBitmap(image, { imageOrientation: 'from-image' })
    .catch(() => { throw new Error(invalid) })
  try {
    const { width, height } = bitmap
    if (!(width === frame.width && height === frame.height) && !(width === frame.height && height === frame.width))
      throw new Error(invalid)
    const size = thumbnailSize
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = size
    const ctx = canvas.getContext('2d', { colorSpace: 'srgb', alpha: false })
    if (!ctx) throw new Error('The browser could not prepare the reference image.')
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, size, size)
    ctx.imageSmoothingQuality = 'high'
    const scale = size / Math.max(width, height)
    const w = Math.max(1, Math.round(width * scale)), h = Math.max(1, Math.round(height * scale))
    ctx.drawImage(bitmap, Math.floor((size - w) / 2), Math.floor((size - h) / 2), w, h)
    const pixels = ctx.getImageData(0, 0, size, size).data
    let rgb = ''
    for (let i = 0; i < pixels.length; i += 4) rgb += String.fromCharCode(pixels[i], pixels[i + 1], pixels[i + 2])
    return btoa(rgb)
  } finally { bitmap.close() }
}
