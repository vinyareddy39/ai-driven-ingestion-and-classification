import * as pdfjsLib from 'pdfjs-dist';
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

// Persistent caches across StrictMode remounts; only revoked when batch/files are cleared
const localFileById = new Map<string, File>();
const localFileByName = new Map<string, File>();
const imageUrlCache = new Map<string, string>();
const thumbUrlCache = new Map<string, string>();
const pdfPageCache = new Map<string, string>();
const pdfBytesCache = new Map<string, ArrayBuffer>();

export function registerLocalFilesForBatch(batchId: string, files: File[]) {
  for (const f of files) {
    localFileByName.set(`${batchId}:${f.name}`, f);
    localFileByName.set(f.name, f);
  }
}

export function bindBatchFilesToLocalFiles(batchId: string, batchFiles: { id: string; name: string }[]) {
  for (const bf of batchFiles) {
    if (localFileById.has(bf.id)) continue;
    const match = localFileByName.get(`${batchId}:${bf.name}`) || localFileByName.get(bf.name);
    if (match) {
      localFileById.set(bf.id, match);
    }
  }
}

export function getLocalFile(fileId: string, fileName?: string, batchId?: string): File | undefined {
  return (
    localFileById.get(fileId) ||
    (batchId && fileName ? localFileByName.get(`${batchId}:${fileName}`) : undefined) ||
    (fileName ? localFileByName.get(fileName) : undefined)
  );
}

export function clearLocalPreviewCaches() {
  for (const url of imageUrlCache.values()) URL.revokeObjectURL(url);
  for (const url of thumbUrlCache.values()) URL.revokeObjectURL(url);
  for (const url of pdfPageCache.values()) URL.revokeObjectURL(url);
  imageUrlCache.clear();
  thumbUrlCache.clear();
  pdfPageCache.clear();
  pdfBytesCache.clear();
  localFileById.clear();
  localFileByName.clear();
}

export function isImageFile(file: File): boolean {
  const ext = file.name.split('.').pop()?.toLowerCase() || '';
  return file.type.startsWith('image/') || ['png', 'jpg', 'jpeg', 'webp', 'bmp', 'gif'].includes(ext);
}

export function isPdfFile(file: File): boolean {
  const ext = file.name.split('.').pop()?.toLowerCase() || '';
  return file.type === 'application/pdf' || ext === 'pdf';
}

export async function getOrCreateImagePreview(fileId: string, file: File): Promise<{ fullUrl: string; thumbUrl?: string }> {
  let fullUrl = imageUrlCache.get(fileId);
  if (!fullUrl) {
    fullUrl = URL.createObjectURL(file);
    imageUrlCache.set(fileId, fullUrl);
  }

  let thumbUrl = thumbUrlCache.get(fileId);
  if (!thumbUrl && file.size > 800 * 1024 && typeof createImageBitmap === 'function') {
    try {
      const bmp = await createImageBitmap(file, { resizeWidth: 900 });
      const canvas = document.createElement('canvas');
      canvas.width = bmp.width;
      canvas.height = bmp.height;
      const ctx = canvas.getContext('2d');
      if (ctx) {
        ctx.drawImage(bmp, 0, 0);
        const blob = await new Promise<Blob | null>((res) => canvas.toBlob(res, 'image/jpeg', 0.82));
        if (blob) {
          thumbUrl = URL.createObjectURL(blob);
          thumbUrlCache.set(fileId, thumbUrl);
        }
      }
      bmp.close();
    } catch {
      // Fallback directly to fullUrl
    }
  }

  return { fullUrl, thumbUrl };
}

export function getCachedPdfPreviewUrl(fileId: string, pageNum: number): string | undefined {
  return pdfPageCache.get(`${fileId}:${pageNum}`);
}

export async function renderPdfPageToUrl(
  fileId: string,
  file: File,
  pageNum: number,
  onRenderTask?: (task: { cancel: () => void }) => void,
  signal?: AbortSignal
): Promise<string> {
  const cacheKey = `${fileId}:${pageNum}`;
  const cached = pdfPageCache.get(cacheKey);
  if (cached) return cached;

  let baseBuf = pdfBytesCache.get(fileId);
  if (!baseBuf) {
    baseBuf = await file.arrayBuffer();
    pdfBytesCache.set(fileId, baseBuf);
  }
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');

  // Always pass a fresh copy (buffer.slice(0)) because pdf.js worker transfers the buffer
  const copy = new Uint8Array(baseBuf.slice(0));
  const loadingTask = pdfjsLib.getDocument({ data: copy });
  const pdf = await loadingTask.promise;
  if (signal?.aborted) {
    loadingTask.destroy();
    throw new DOMException('Aborted', 'AbortError');
  }

  const safePage = Math.max(1, Math.min(pageNum, pdf.numPages || 1));
  const page = await pdf.getPage(safePage);
  const viewport = page.getViewport({ scale: 1.15 });

  const canvas = document.createElement('canvas');
  canvas.width = Math.ceil(viewport.width);
  canvas.height = Math.ceil(viewport.height);
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('Canvas 2D context unavailable');
  ctx.clearRect(0, 0, canvas.width, canvas.height);

  const renderTask = page.render({ canvasContext: ctx, viewport, canvas });
  if (onRenderTask) onRenderTask(renderTask);

  await renderTask.promise;
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');

  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.88));
  if (!blob) throw new Error('Failed to encode rendered PDF page');

  const outUrl = URL.createObjectURL(blob);
  pdfPageCache.set(cacheKey, outUrl);
  loadingTask.destroy();
  return outUrl;
}

export async function prefetchLocalPreview(fileId: string, file: File): Promise<void> {
  try {
    if (isImageFile(file)) {
      await getOrCreateImagePreview(fileId, file);
    } else if (isPdfFile(file)) {
      await renderPdfPageToUrl(fileId, file, 1);
    }
  } catch {
    // Background prefetch failures are non-fatal
  }
}
