import React, { useEffect, useRef, useState } from 'react';
import { api, pingBackendWithColdStartRetry, BatchItem, BatchPersonalDetailsResponse, FieldItem, FileItem, TableItem, User } from './api/client';
import {
  bindBatchFilesToLocalFiles,
  clearLocalPreviewCaches,
  getLocalFile,
  getOrCreateImagePreview,
  isImageFile,
  isPdfFile,
  prefetchLocalPreview,
  registerLocalFilesForBatch,
  renderPdfPageToUrl,
} from './utils/localPreview';

type ViewMode = 'auth' | 'dash' | 'proc' | 'results' | 'view';

interface StagedFile {
  id: string;
  file: File;
  relativePath: string;
  folder: string;
}

interface SkippedFile {
  name: string;
  relativePath: string;
  reason: string;
}

const STRUCTURE_TYPES = [
  { value: 'label_value_pair', label: 'Label-Value' },
  { value: 'form_row', label: 'Form Row' },
  { value: 'heading', label: 'Heading' },
  { value: 'paragraph', label: 'Paragraph' },
  { value: 'table', label: 'Table' },
  { value: 'list', label: 'List' },
  { value: 'checkbox_group', label: 'Checkbox/Radio' },
  { value: 'signature_stamp', label: 'Signature/Stamp' },
  { value: 'handwriting', label: 'Handwriting' },
  { value: 'image_logo', label: 'Image/Logo' },
  { value: 'chart_diagram', label: 'Chart/Diagram' },
  { value: 'barcode_qr', label: 'Barcode/QR' },
  { value: 'header_footer', label: 'Header/Footer' },
  { value: 'footnote', label: 'Footnote' },
  { value: 'watermark', label: 'Watermark' },
  { value: 'side_by_side', label: 'Side-by-Side' },
  { value: 'other', label: 'Other' },
];

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [view, setView] = useState<ViewMode>('auth');
  const [authMode, setAuthMode] = useState<'in' | 'reg'>('in');
  const [authName, setAuthName] = useState('');
  const [authEmail, setAuthEmail] = useState('');
  const [authPassword, setAuthPassword] = useState('');
  const [authError, setAuthError] = useState('');
  const [authSuccess, setAuthSuccess] = useState('');

  // Batches & Processing
  const [currentBatchId, setCurrentBatchId] = useState<string | null>(null);
  const [batch, setBatch] = useState<BatchItem | null>(null);
  const [pastBatches, setPastBatches] = useState<any[]>([]);
  const [isUploading, setIsUploading] = useState(false);
  const [isDragOver, setIsDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // View / Edit Screen
  const [activeFileIndex, setActiveFileIndex] = useState(0);
  const [draftFields, setDraftFields] = useState<FieldItem[]>([]);
  const [draftTables, setDraftTables] = useState<TableItem[]>([]);
  const [savedToast, setSavedToast] = useState('');
  const [highlightedBbox, setHighlightedBbox] = useState<number[] | null>(null);
  const [activeDetailIdx, setActiveDetailIdx] = useState<number | null>(null);
  const [unlockPassword, setUnlockPassword] = useState('');
  const [unlockError, setUnlockError] = useState('');
  const [isUnlocking, setIsUnlocking] = useState(false);
  const [zoomLevel, setZoomLevel] = useState(1.0);
  const [previewView, setPreviewView] = useState<'cleaned' | 'original'>('cleaned');
  const [labelSuggestions, setLabelSuggestions] = useState<string[]>([]);
  const [activeTab, setActiveTab] = useState<'details' | 'raw_text'>('details');
  const [detailsViewMode, setDetailsViewMode] = useState<'row' | 'table'>('row');
  const [unmaskedFieldIndices, setUnmaskedFieldIndices] = useState<Record<number, boolean>>({});
  const [expandedRowMeta, setExpandedRowMeta] = useState<Record<number, boolean>>({});
  const [showMoreDetails, setShowMoreDetails] = useState(false);
  const [workerStatus, setWorkerStatus] = useState<string>('Ready');
  const [externalAiWarning, setExternalAiWarning] = useState<string | null>(null);
  const [isWakingUp, setIsWakingUp] = useState(false);
  const [wakingElapsed, setWakingElapsed] = useState(0);
  const [isExportingAccount, setIsExportingAccount] = useState(false);

  // Batch Personal Information Modal
  const [showPersonalModal, setShowPersonalModal] = useState(false);
  const [personalLoading, setPersonalLoading] = useState(false);
  const [personalError, setPersonalError] = useState('');
  const [personalData, setPersonalData] = useState<BatchPersonalDetailsResponse | null>(null);
  const [revealedPersonalKeys, setRevealedPersonalKeys] = useState<Record<string, boolean>>({});
  const [addingForFileId, setAddingForFileId] = useState<string | null>(null);
  const [addLabel, setAddLabel] = useState('');
  const [addValue, setAddValue] = useState('');
  const [editingOverride, setEditingOverride] = useState<{ fileId: string; overrideId: string; label: string; value: string } | null>(null);
  const [personalActionBusy, setPersonalActionBusy] = useState(false);
  const [showMoreMenu, setShowMoreMenu] = useState(false);
  const [collapsedPersonalGroups, setCollapsedPersonalGroups] = useState<Record<string, boolean>>({});
  const [previewPage, setPreviewPage] = useState<number>(1);
  const [pageFilter, setPageFilter] = useState<number | 'all'>('all');
  const [previewObjectUrl, setPreviewObjectUrl] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState<boolean>(false);
  const [previewError, setPreviewError] = useState<string>('');
  const [previewRetryNonce, setPreviewRetryNonce] = useState<number>(0);

  const activeFile = view === 'view' && batch ? batch.files[activeFileIndex] : undefined;
  const activeFileId = activeFile?.id || '';

  useEffect(() => {
    setZoomLevel(1.0);
    setPreviewPage(1);
    setHighlightedBbox(null);
    setActiveDetailIdx(null);
    setPreviewError('');
  }, [activeFileId]);

  useEffect(() => {
    if (view !== 'view' || !activeFileId || !activeFile) {
      setPreviewObjectUrl(null);
      setPreviewError('');
      setPreviewLoading(false);
      return;
    }

    const controller = new AbortController();
    let activeRenderTask: { cancel: () => void } | null = null;
    let timeoutId: ReturnType<typeof setTimeout> | null = null;
    const tag = `${activeFileId}:${previewPage}`;

    console.time(`preview:file-selected:${tag}`);
    console.time(`preview:blob-ready:${tag}`);
    console.time(`preview:decoded-or-rendered:${tag}`);
    console.time(`preview:shown:${tag}`);

    setPreviewLoading(true);
    setPreviewError('');

    const run = async () => {
      try {
        const timeoutPromise = new Promise<never>((_, reject) => {
          timeoutId = setTimeout(() => reject(new Error('Preview timed out after 10s')), 10000);
        });

        const localFile = getLocalFile(activeFileId, activeFile.name, batch?.id);
        console.timeEnd(`preview:blob-ready:${tag}`);
        if (!localFile) {
          throw new Error('Local file blob not available in this browser session');
        }

        const renderPromise = (async () => {
          if (isImageFile(localFile)) {
            const { fullUrl, thumbUrl } = await getOrCreateImagePreview(activeFileId, localFile);
            if (controller.signal.aborted) return;
            if (thumbUrl) {
              setPreviewObjectUrl(thumbUrl);
              setPreviewLoading(false);
            }
            setPreviewObjectUrl(fullUrl);
            console.timeEnd(`preview:decoded-or-rendered:${tag}`);
          } else if (isPdfFile(localFile)) {
            const pdfUrl = await renderPdfPageToUrl(
              activeFileId,
              localFile,
              previewPage,
              (task) => {
                activeRenderTask = task;
              },
              controller.signal
            );
            if (controller.signal.aborted) return;
            setPreviewObjectUrl(pdfUrl);
            console.timeEnd(`preview:decoded-or-rendered:${tag}`);
          } else {
            throw new Error(`Unsupported file type for preview: ${localFile.name}`);
          }
        })();

        await Promise.race([renderPromise, timeoutPromise]);
        if (!controller.signal.aborted) {
          setPreviewLoading(false);
          console.timeEnd(`preview:file-selected:${tag}`);
          console.timeEnd(`preview:shown:${tag}`);

          // Prefetch adjacent previews in background
          if (batch) {
            const neighbors = [batch.files[activeFileIndex - 1], batch.files[activeFileIndex + 1]].filter(Boolean);
            setTimeout(() => {
              for (const nf of neighbors) {
                const nLocal = getLocalFile(nf.id, nf.name, batch.id);
                if (nLocal) prefetchLocalPreview(nf.id, nLocal);
              }
            }, 30);
          }
        }
      } catch (err: any) {
        if (controller.signal.aborted || err?.name === 'AbortError' || err?.name === 'RenderingCancelledException') {
          return;
        }
        console.error('Preview failed:', err);
        setPreviewObjectUrl(null);
        setPreviewError(err?.message || 'Preview failed');
      } finally {
        if (timeoutId) clearTimeout(timeoutId);
        if (!controller.signal.aborted) {
          setPreviewLoading(false);
        }
      }
    };

    run();

    return () => {
      controller.abort();
      if (timeoutId) clearTimeout(timeoutId);
      if (activeRenderTask) {
        try {
          activeRenderTask.cancel();
        } catch {
          // Ignore cancel errors
        }
      }
    };
  }, [view, activeFileId, previewPage, previewRetryNonce]);

  const refreshPersonalAndBatch = async (targetBatchId: string) => {
    const [bRes, pdRes] = await Promise.all([
      api.getBatch(targetBatchId),
      api.getBatchPersonalDetails(targetBatchId),
    ]);
    setBatch(bRes);
    setPersonalData(pdRes);
  };

  useEffect(() => {
    const resizeAll = () => {
      document.querySelectorAll<HTMLTextAreaElement>('textarea.fr-value-area, textarea.table-cell-input').forEach((el) => {
        el.style.height = 'auto';
        el.style.height = `${el.scrollHeight}px`;
      });
    };
    const raf = requestAnimationFrame(resizeAll);
    window.addEventListener('resize', resizeAll);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', resizeAll);
    };
  }, [view, draftFields, draftTables, unmaskedFieldIndices]);

  useEffect(() => {
    setPersonalData(null);
    setRevealedPersonalKeys({});
    setAddingForFileId(null);
    setEditingOverride(null);
    if (showPersonalModal && batch?.id) {
      setPersonalLoading(true);
      setPersonalError('');
      api.getBatchPersonalDetails(batch.id)
        .then((res) => setPersonalData(res))
        .catch((err: any) => setPersonalError(err?.message || 'Failed to load personal details.'))
        .finally(() => setPersonalLoading(false));
    }
  }, [batch?.id, batch?.files?.length]);

  // Staged Files & Folder Upload Preview
  const [stagedFiles, setStagedFiles] = useState<StagedFile[]>([]);
  const [skippedFiles, setSkippedFiles] = useState<SkippedFile[]>([]);
  const [showPreview, setShowPreview] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<{ current: number; total: number } | null>(null);
  const [folderFilter, setFolderFilter] = useState('');
  const folderInputRef = useRef<HTMLInputElement | null>(null);

  // Initial auth check, cold start wake-up, & worker health check
  useEffect(() => {
    let isMounted = true;

    const initApp = async () => {
      // Check backend availability with friendly cold-start wake-up message
      await pingBackendWithColdStartRetry((waking, elapsed) => {
        if (isMounted) {
          setIsWakingUp(waking);
          setWakingElapsed(elapsed);
        }
      });

      if (!isMounted) return;
      setIsWakingUp(false);

      api.getWorkerHealth().then((h: any) => {
        if (isMounted) {
          setWorkerStatus(h.status === 'healthy' ? 'Ready' : 'Degraded');
          if (h.external_ai_warning) {
            setExternalAiWarning(h.external_ai_warning);
          } else {
            setExternalAiWarning(null);
          }
        }
      }).catch(() => {
        if (isMounted) setWorkerStatus('Offline');
      });

      const token = localStorage.getItem('token');
      if (token) {
        api
          .getMe()
          .then((u) => {
            if (!isMounted) return;
            if (u) {
              setUser(u);
              setView('dash');
              loadPastBatches();
            } else {
              setUser(null);
              setView('auth');
            }
          })
          .catch(() => {
            if (!isMounted) return;
            setUser(null);
            setView('auth');
          });
      } else {
        if (!isMounted) return;
        setUser(null);
        setView('auth');
      }
    };

    initApp();
    return () => {
      isMounted = false;
    };
  }, []);

  const handleExportAccount = async () => {
    try {
      setIsExportingAccount(true);
      const blob = await api.exportAccountData();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `account_backup_${new Date().toISOString().replace(/[:.]/g, '-')}.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err: any) {
      alert(`Account export failed: ${err.message || 'Unknown error'}`);
    } finally {
      setIsExportingAccount(false);
    }
  };

  const loadPastBatches = async () => {
    try {
      const list = await api.listBatches();
      setPastBatches(list);
    } catch {
      // Ignored
    }
  };

  // Polling during processing
  useEffect(() => {
    if (view !== 'proc' || !currentBatchId) return;

    let isMounted = true;
    const interval = setInterval(async () => {
      try {
        const b = await api.getBatch(currentBatchId);
        if (!isMounted) return;
        setBatch(b);

        // Check if all files are Done or Failed
        const allFinished =
          b.files.length > 0 &&
          b.files.every((f) => f.stage === 'Done' || f.stage === 'Failed');
        if (allFinished) {
          clearInterval(interval);
          setTimeout(() => {
            if (isMounted) setView('results');
          }, 800);
        }
      } catch (err: any) {
        if (err?.status === 404 || err?.message?.includes('404')) {
          clearInterval(interval);
          setBatch(null);
          setCurrentBatchId(null);
          setView('dash');
          return;
        }
      }
    }, 1000);

    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, [view, currentBatchId]);

  // Auth Handlers
  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError('');
    setAuthSuccess('');

    const email = authEmail.trim();
    const pw = authPassword;

    if (authMode === 'reg' && !authName.trim()) {
      setAuthError('Enter your name.');
      return;
    }
    if (!/^\S+@\S+\.\S+$/.test(email)) {
      setAuthError('Enter a valid email address.');
      return;
    }
    if (pw.length < 6) {
      setAuthError('Password needs at least 6 characters.');
      return;
    }

    try {
      if (authMode === 'reg') {
        await api.register(authName, email, pw);
        setAuthMode('in');
        setAuthSuccess('Registered. Now sign in.');
        setAuthPassword('');
      } else {
        const res = await api.login(email, pw);
        setUser(res.user);
        setView('dash');
        loadPastBatches();
      }
    } catch (err: any) {
      setAuthError(err.message || 'Authentication failed');
    }
  };

  const handleLogout = async () => {
    await api.logout();
    setUser(null);
    clearLocalPreviewCaches();
    setBatch(null);
    setCurrentBatchId(null);
    setDraftFields([]);
    setDraftTables([]);
    setView('auth');
  };

  // Supported File Extensions: Accept PDF, images, Word documents, text, spreadsheets, email.
  const SUPPORTED_EXTS = ['.pdf', '.png', '.jpg', '.jpeg', '.docx', '.doc', '.txt', '.csv', '.xlsx', '.eml', '.tiff', '.tif', '.bmp'];

  // Recursive folder traversal via webkitGetAsEntry
  const traverseFileSystemEntry = async (
    entry: any,
    parentPath: string = ''
  ): Promise<{ file: File; relativePath: string }[]> => {
    const results: { file: File; relativePath: string }[] = [];
    if (!entry) return results;

    if (entry.isFile) {
      const file = await new Promise<File>((resolve, reject) => {
        entry.file(resolve, reject);
      });
      const relativePath = parentPath ? `${parentPath}/${file.name}` : file.name;
      results.push({ file, relativePath });
    } else if (entry.isDirectory) {
      const currentPath = parentPath ? `${parentPath}/${entry.name}` : entry.name;
      const dirReader = entry.createReader();

      // Read entries in batches until empty
      const readAllEntries = async (): Promise<any[]> => {
        const all: any[] = [];
        while (true) {
          const batch = await new Promise<any[]>((resolve, reject) => {
            dirReader.readEntries(resolve, reject);
          });
          if (!batch || batch.length === 0) break;
          all.push(...batch);
        }
        return all;
      };

      try {
        const entries = await readAllEntries();
        for (const child of entries) {
          const subResults = await traverseFileSystemEntry(child, currentPath);
          results.push(...subResults);
        }
      } catch (err) {
        console.warn('Error reading directory entry:', err);
      }
    }

    return results;
  };

  const processStagedFiles = (items: { file: File; relativePath: string }[]) => {
    const valid: StagedFile[] = [];
    const skipped: SkippedFile[] = [];

    items.forEach((item, idx) => {
      const name = item.file.name;
      const ext = '.' + name.split('.').pop()?.toLowerCase();
      // Skip hidden files, system files, or unsupported formats
      if (
        name.startsWith('.') ||
        name.toLowerCase() === 'thumbs.db' ||
        name.toLowerCase() === 'desktop.ini' ||
        !SUPPORTED_EXTS.includes(ext)
      ) {
        skipped.push({
          name: name,
          relativePath: item.relativePath,
          reason: !SUPPORTED_EXTS.includes(ext) ? 'not supported' : 'system/hidden file',
        });
      } else {
        const folder = item.relativePath.includes('/')
          ? item.relativePath.substring(0, item.relativePath.lastIndexOf('/'))
          : 'Root / No folder';
        valid.push({
          id: `${item.relativePath}_${idx}_${Date.now()}_${Math.random()}`,
          file: item.file,
          relativePath: item.relativePath,
          folder: folder,
        });
      }
    });

    if (valid.length === 0 && skipped.length === 0) return;

    setStagedFiles((prev) => [...prev, ...valid]);
    setSkippedFiles((prev) => [...prev, ...skipped]);
    setShowPreview(true);
  };

  const removeStagedFile = (id: string) => {
    setStagedFiles((prev) => prev.filter((f) => f.id !== id));
  };

  const removeStagedFolder = (folderName: string) => {
    setStagedFiles((prev) => prev.filter((f) => f.folder !== folderName));
  };

  const clearStagedFiles = () => {
    setStagedFiles([]);
    setSkippedFiles([]);
    setShowPreview(false);
  };

  const handleStartReading = async () => {
    if (stagedFiles.length === 0) return;
    setIsUploading(true);
    setUploadProgress({ current: 0, total: stagedFiles.length });

    try {
      const batchName = `Batch · ${stagedFiles.length} files`;
      const batchRes = await api.initBatch(batchName);
      const batchId = batchRes.id;
      setCurrentBatchId(batchId);
      registerLocalFilesForBatch(batchId, stagedFiles.map((s) => s.file));

      // Upload in chunks of 5 with retry
      const CHUNK_SIZE = 5;
      let uploadedCount = 0;

      for (let i = 0; i < stagedFiles.length; i += CHUNK_SIZE) {
        const chunk = stagedFiles.slice(i, i + CHUNK_SIZE);
        const chunkFiles = chunk.map((c) => c.file);
        const chunkPaths = chunk.map((c) => c.relativePath);

        await api.appendBatchFiles(batchId, chunkFiles, chunkPaths);
        uploadedCount += chunk.length;
        setUploadProgress({ current: uploadedCount, total: stagedFiles.length });
      }

      await api.startBatch(batchId);
      const initialBatch = await api.getBatch(batchId);
      bindBatchFilesToLocalFiles(batchId, initialBatch.files);
      setBatch(initialBatch);
      clearStagedFiles();
      setView('proc');
    } catch (err: any) {
      alert(err.message || 'Upload failed');
    } finally {
      setIsUploading(false);
      setUploadProgress(null);
    }
  };

  // Open an existing batch from history
  const openBatch = async (batchId: string) => {
    try {
      const b = await api.getBatch(batchId);
      setBatch(b);
      setCurrentBatchId(b.id);
      const allFinished =
        b.files.length > 0 &&
        b.files.every((f) => f.stage === 'Done' || f.stage === 'Failed');
      setView(allFinished ? 'results' : 'proc');
    } catch (err: any) {
      alert(`Could not open batch: ${err.message}`);
    }
  };

  const fetchSuggestions = (docType?: string) => {
    api.getLabelSuggestions(docType).then((sugs) => {
      if (Array.isArray(sugs) && sugs.length > 0) {
        setLabelSuggestions(sugs);
      }
    }).catch(() => {});
  };

  // Open View Screen
  const openView = (index: number) => {
    if (!batch || !batch.files[index]) return;
    setPreviewPage(1);
    setPageFilter('all');
    setActiveFileIndex(index);
    const f = batch.files[index];
    const mapped = f.fields.map((x) => ({
      ...x,
      orig_label: x.orig_label !== undefined ? x.orig_label : x.label,
      orig: x.orig !== undefined ? x.orig : x.value,
      is_edited: Boolean(x.is_edited || x.src === 'edited'),
    }));
    mapped.sort((a, b) => {
      const aEmpty = !a.label || !a.label.trim();
      const bEmpty = !b.label || !b.label.trim();
      if (aEmpty !== bEmpty) return aEmpty ? 1 : -1;
      return (a.page || 1) - (b.page || 1);
    });
    setDraftFields(mapped);
    setDraftTables(f.tables ? JSON.parse(JSON.stringify(f.tables)) : []);
    fetchSuggestions(f.type);
    setSavedToast('');
    setHighlightedBbox(null);
    setActiveDetailIdx(null);
    setUnlockPassword('');
    setUnlockError('');
    setView('view');
  };

  const handleDetailClick = (idx: number, bbox?: number[] | null) => {
    setActiveDetailIdx(idx);
    const targetPage = draftFields[idx]?.page || 1;
    setPreviewPage(targetPage);
    if (bbox && Array.isArray(bbox) && bbox.length === 4) {
      setHighlightedBbox(bbox);
    } else {
      setHighlightedBbox(null);
    }
  };

  const handleUnlockFile = async (fileId: string) => {
    if (!unlockPassword) return;
    setIsUnlocking(true);
    setUnlockError('');
    try {
      await api.unlockFile(fileId, unlockPassword);
      if (currentBatchId) {
        const refreshed = await api.getBatch(currentBatchId);
        setBatch(refreshed);
        const f = refreshed.files[activeFileIndex];
        if (f) {
          const mapped = f.fields.map((x) => ({
            ...x,
            orig_label: x.orig_label !== undefined ? x.orig_label : x.label,
            orig: x.orig !== undefined ? x.orig : x.value,
            is_edited: Boolean(x.is_edited || x.src === 'edited'),
          }));
          mapped.sort((a, b) => {
            const aEmpty = !a.label || !a.label.trim();
            const bEmpty = !b.label || !b.label.trim();
            if (aEmpty !== bEmpty) return aEmpty ? 1 : -1;
            return (a.page || 1) - (b.page || 1);
          });
          setDraftFields(mapped);
          setDraftTables(f.tables ? JSON.parse(JSON.stringify(f.tables)) : []);
        }
      }
      setUnlockPassword('');
    } catch (err: any) {
      setUnlockError(err.message || 'Incorrect password.');
    } finally {
      setIsUnlocking(false);
    }
  };

  // View Screen Field operations
  const updateDraft = (i: number, key: 'label' | 'value', val: string) => {
    setDraftFields((prev) => {
      const copy = [...prev];
      const item = { ...copy[i], [key]: val };
      const origVal = item.orig !== undefined ? item.orig : item.value;
      const origLbl = item.orig_label !== undefined ? item.orig_label : item.label;
      if (item.src !== 'added') {
        if (item.value !== origVal || item.label !== origLbl) {
          item.src = 'edited';
          item.is_edited = true;
        } else {
          item.src = 'read';
          item.is_edited = false;
        }
      }
      copy[i] = item;
      return copy;
    });
    setSavedToast('');
  };

  const removeDraftRow = (i: number) => {
    setDraftFields((prev) => prev.filter((_, idx) => idx !== i));
    setSavedToast('');
  };

  const addDetailRow = () => {
    setDraftFields((prev) => [
      ...prev,
      { label: '', orig_label: '', value: '', orig: '', conf: 1.0, src: 'added', is_edited: false },
    ]);
    setSavedToast('');
  };

  const handleAcceptSuggestion = (i: number) => {
    setDraftFields((prev) => {
      const copy = [...prev];
      if (!copy[i]) return prev;
      const item = { ...copy[i] };
      item.label = item.suggested_label || item.label;
      item.src = 'verified';
      item.is_edited = true;
      copy[i] = item;
      return copy;
    });
    setSavedToast('Suggestion accepted as verified.');
    setTimeout(() => setSavedToast(''), 3000);
  };

  const handleSelectAlternative = (i: number, altLabel: string) => {
    setDraftFields((prev) => {
      const copy = [...prev];
      if (!copy[i]) return prev;
      const item = { ...copy[i] };
      item.label = altLabel;
      item.src = 'verified';
      item.is_edited = true;
      copy[i] = item;
      return copy;
    });
    setSavedToast(`Selected alternative label: ${altLabel}`);
    setTimeout(() => setSavedToast(''), 3000);
  };

  const handleAcceptAllSuggestions = async (fileId: string) => {
    try {
      await api.acceptAllSuggestions(fileId);
      setDraftFields((prev) =>
        prev.map((item) =>
          item.suggested_label || item.src === 'generated'
            ? {
                ...item,
                label: item.suggested_label || item.label,
                src: 'verified',
                is_edited: true,
              }
            : item
        )
      );
      setSavedToast('All suggestions accepted as verified.');
      setTimeout(() => setSavedToast(''), 3000);
    } catch (err: any) {
      alert(err.message || 'Failed to accept suggestions');
    }
  };

  const handlePromoteDetail = async (fileId: string, fieldId?: string, i?: number) => {
    if (!fieldId) return;
    try {
      await api.promoteDetail(fileId, fieldId);
      setDraftFields((prev) => {
        const copy = [...prev];
        if (i !== undefined && copy[i]) {
          copy[i] = { ...copy[i], is_promoted: true, in_more_details: false };
        }
        return copy;
      });
      setSavedToast('Detail promoted to key details.');
      setTimeout(() => setSavedToast(''), 3000);
    } catch (err: any) {
      alert(err.message || 'Failed to promote detail');
    }
  };

  const handleAcceptSplit = async (fileId: string, fieldId?: string, i?: number) => {
    if (!fieldId) return;
    try {
      await api.acceptSplit(fileId, fieldId);
      if (currentBatchId) {
        const refreshed = await api.getBatch(currentBatchId);
        setBatch(refreshed);
        const f = refreshed.files[activeFileIndex];
        if (f) {
          setDraftFields(f.fields.map((x) => ({ ...x })));
        }
      }
      setSavedToast('Split suggestion accepted.');
      setTimeout(() => setSavedToast(''), 3000);
    } catch (err: any) {
      alert(err.message || 'Failed to accept split');
    }
  };

  const handleDismissSplit = (i: number) => {
    setDraftFields((prev) => {
      const copy = [...prev];
      if (copy[i]) copy[i] = { ...copy[i], split_suggestion: null };
      return copy;
    });
  };

  const handleReclassifyRegion = async (fileId: string, regionId: string, newType: string, fieldIdx?: number) => {
    try {
      await api.reclassifyRegion(fileId, regionId, newType);
      const GROUP_MAP: Record<string, string> = {
        label_value_pair: 'fields', form_row: 'fields', heading: 'fields',
        paragraph: 'fields', footnote: 'fields', header_footer: 'fields',
        watermark: 'fields', side_by_side: 'fields', other: 'fields',
        table: 'tables', list: 'lists', checkbox_group: 'checkboxes',
        signature_stamp: 'signatures_and_stamps', handwriting: 'signatures_and_stamps',
        image_logo: 'images_and_charts', chart_diagram: 'images_and_charts',
        barcode_qr: 'codes',
      };
      setDraftFields((prev) =>
        prev.map((item, idx) => {
          if (item.region_id === regionId || (fieldIdx !== undefined && idx === fieldIdx)) {
            return {
              ...item,
              structure_type: newType,
              structure_group: GROUP_MAP[newType] || 'fields',
              structure_confidence: 1.0,
              src: 'edited',
              is_edited: true,
            };
          }
          return item;
        })
      );
      setSavedToast(`Reclassified region to ${newType}. Correction stored.`);
      setTimeout(() => setSavedToast(''), 3500);
    } catch (err: any) {
      setSavedToast(`Reclassification failed: ${err.message}`);
      setTimeout(() => setSavedToast(''), 3500);
    }
  };

  const handleBulkVerifyClean = async (batchId: string) => {
    try {
      const res = await api.bulkVerifyClean(batchId);
      const refreshed = await api.getBatch(batchId);
      setBatch(refreshed);
      setSavedToast(`Bulk verified ${res.verified_count} clean documents.`);
      setTimeout(() => setSavedToast(''), 4000);
    } catch (err: any) {
      alert(err.message || 'Bulk verify failed');
    }
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (view !== 'view' || !batch) return;
      const target = e.target as HTMLElement | null;
      const tagName = target?.tagName?.toLowerCase();
      const isInput = tagName === 'input' || tagName === 'textarea' || target?.isContentEditable;

      if (!isInput) {
        if (e.key === '[') {
          e.preventDefault();
          if (activeFileIndex > 0) navFile(activeFileIndex - 1);
        } else if (e.key === ']') {
          e.preventDefault();
          if (activeFileIndex < batch.files.length - 1) navFile(activeFileIndex + 1);
        } else if (e.key === 'Delete' && activeDetailIdx !== null) {
          e.preventDefault();
          removeDraftRow(activeDetailIdx);
        }
      } else if (e.key === 'Enter' && activeDetailIdx !== null) {
        const cur = draftFields[activeDetailIdx];
        if (cur && (cur.suggested_label || cur.src === 'generated')) {
          handleAcceptSuggestion(activeDetailIdx);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [view, batch, activeFileIndex, activeDetailIdx, draftFields]);

  const saveChanges = async () => {
    if (!batch || !batch.files[activeFileIndex]) return;
    const file = batch.files[activeFileIndex];

    const cleanFields = draftFields.filter(
      (x) => x.label.trim() || x.value.trim()
    );

    // Prevent duplicate labels in one document unless defined as a list
    const seen = new Set<string>();
    const listAllowed = new Set(['line_items', 'items', 'notes', 'entries', 'diagnoses', 'medications', 'procedures']);
    for (const item of cleanFields) {
      const lbl = item.label.trim().toLowerCase();
      if (!lbl) continue;
      const isList = lbl.endsWith('[]') || lbl.endsWith('_list') || listAllowed.has(lbl);
      if (!isList && seen.has(lbl)) {
        alert(`Duplicate label "${item.label.trim()}" is not allowed in this document unless defined as a list.`);
        return;
      }
      seen.add(lbl);
    }

    // Sort: labelled rows first, unlabelled rows below
    cleanFields.sort((a, b) => {
      const aEmpty = !a.label || !a.label.trim();
      const bEmpty = !b.label || !b.label.trim();
      if (aEmpty !== bEmpty) return aEmpty ? 1 : -1;
      return (a.page || 1) - (b.page || 1);
    });

    const updated = cleanFields.map((x) => {
      const orig = x.orig !== undefined ? x.orig : x.value;
      const orig_label = x.orig_label !== undefined ? x.orig_label : x.label;
      let src = x.src || 'read';
      let is_edited = Boolean(x.is_edited);
      if (src !== 'added') {
        if (x.value !== orig || x.label !== orig_label) {
          src = 'edited';
          is_edited = true;
        } else if (src === 'edited' && x.value === orig && x.label === orig_label) {
          src = 'read';
          is_edited = false;
        }
      }
      return { ...x, orig, orig_label, src, is_edited };
    });

    try {
      const res = await api.updateFields(file.id, updated);
      if (draftTables) {
        await api.updateTables(file.id, draftTables);
      }
      // Refresh batch data
      const refreshedBatch = await api.getBatch(batch.id);
      setBatch(refreshedBatch);
      setDraftFields(updated);
      fetchSuggestions(file.type);
      const timeStr = new Date().toLocaleTimeString([], {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      });
      setSavedToast(`Saved at ${timeStr}. It stays after a refresh.`);
    } catch (err: any) {
      alert(`Save error: ${err.message}`);
    }
  };

  // Navigate between files in view screen
  const navFile = (newIdx: number) => {
    if (!batch || newIdx < 0 || newIdx >= batch.files.length) return;
    setActiveFileIndex(newIdx);
    setPreviewPage(1);
    setZoomLevel(1.0);
    setHighlightedBbox(null);
    setActiveDetailIdx(null);
    setPreviewError('');
    const f = batch.files[newIdx];
    const mapped = f.fields.map((x) => ({
      ...x,
      orig_label: x.orig_label !== undefined ? x.orig_label : x.label,
      orig: x.orig !== undefined ? x.orig : x.value,
      is_edited: Boolean(x.is_edited || x.src === 'edited'),
    }));
    mapped.sort((a, b) => {
      const aEmpty = !a.label || !a.label.trim();
      const bEmpty = !b.label || !b.label.trim();
      if (aEmpty !== bEmpty) return aEmpty ? 1 : -1;
      return (a.page || 1) - (b.page || 1);
    });
    setDraftFields(mapped);
    setDraftTables(f.tables ? JSON.parse(JSON.stringify(f.tables)) : []);
    fetchSuggestions(f.type);
    setSavedToast('');
  };

  // Table manipulation functions
  const updateTableHeader = (tableIdx: number, headerIdx: number, newHeader: string) => {
    setDraftTables((prev) => {
      const copy = JSON.parse(JSON.stringify(prev));
      const tbl = copy[tableIdx];
      if (!tbl) return prev;
      const oldHeader = tbl.headers[headerIdx];
      tbl.headers[headerIdx] = newHeader;
      for (const row of tbl.rows) {
        if (oldHeader in row) {
          row[newHeader] = row[oldHeader];
          delete row[oldHeader];
        }
      }
      return copy;
    });
    setSavedToast('');
  };

  const updateTableCell = (tableIdx: number, rowIdx: number, header: string, value: string) => {
    setDraftTables((prev) => {
      const copy = JSON.parse(JSON.stringify(prev));
      const tbl = copy[tableIdx];
      if (!tbl || !tbl.rows[rowIdx]) return prev;
      tbl.rows[rowIdx][header] = value;
      return copy;
    });
    setSavedToast('');
  };

  const addTableRow = (tableIdx: number) => {
    setDraftTables((prev) => {
      const copy = JSON.parse(JSON.stringify(prev));
      const tbl = copy[tableIdx];
      if (!tbl) return prev;
      const newRow: Record<string, string> = {};
      for (const h of tbl.headers) {
        newRow[h] = '';
      }
      tbl.rows.push(newRow);
      return copy;
    });
    setSavedToast('');
  };

  const removeTableRow = (tableIdx: number, rowIdx: number) => {
    setDraftTables((prev) => {
      const copy = JSON.parse(JSON.stringify(prev));
      const tbl = copy[tableIdx];
      if (!tbl) return prev;
      tbl.rows.splice(rowIdx, 1);
      return copy;
    });
    setSavedToast('');
  };

  const handleUpdateDocType = async (fileId: string, newType: string) => {
    try {
      await api.updateFileType(fileId, newType);
      if (batch) {
        setBatch({
          ...batch,
          files: batch.files.map((file) =>
            file.id === fileId ? { ...file, type: newType, status: 'Reviewed' } : file
          ),
        });
      }
      setSavedToast('Document type updated');
      setTimeout(() => setSavedToast(''), 3000);
    } catch (err: any) {
      console.error('Failed to update document type:', err);
    }
  };

  const addTableColumn = (tableIdx: number) => {
    const colName = prompt('Enter new column name:');
    if (!colName || !colName.trim()) return;
    const cleanName = colName.trim();
    setDraftTables((prev) => {
      const copy = JSON.parse(JSON.stringify(prev));
      const tbl = copy[tableIdx];
      if (!tbl) return prev;
      if (!tbl.headers.includes(cleanName)) {
        tbl.headers.push(cleanName);
        for (const row of tbl.rows) {
          row[cleanName] = '';
        }
      }
      return copy;
    });
    setSavedToast('');
  };

  const removeTableColumn = (tableIdx: number, headerIdx: number) => {
    setDraftTables((prev) => {
      const copy = JSON.parse(JSON.stringify(prev));
      const tbl = copy[tableIdx];
      if (!tbl) return prev;
      const headerToRemove = tbl.headers[headerIdx];
      tbl.headers.splice(headerIdx, 1);
      for (const row of tbl.rows) {
        delete row[headerToRemove];
      }
      return copy;
    });
    setSavedToast('');
  };

  const handleClearBatch = async () => {
    if (currentBatchId) {
      try {
        await api.deleteBatch(currentBatchId);
      } catch (err) {
        console.error('Delete error:', err);
      }
    }
    clearLocalPreviewCaches();
    setBatch(null);
    setCurrentBatchId(null);
    loadPastBatches();
    setView('dash');
  };

  // Re-run scanning / extraction ("Do again")
  const handleDoAgain = async (fileId: string) => {
    try {
      await api.retryFile(fileId);
      // Immediately refresh batch to show updated result in UI
      if (currentBatchId) {
        const b = await api.getBatch(currentBatchId);
        setBatch(b);
        const allFinished =
          b.files.length > 0 &&
          b.files.every((f) => f.stage === 'Done' || f.stage === 'Failed');
        setView(allFinished ? 'results' : 'proc');
      }
    } catch (err: any) {
      alert(`Could not retry extraction: ${err.message}`);
    }
  };

  const handleDoAllAgain = async () => {
    if (!currentBatchId) return;
    try {
      await api.retryBatchRateLimited(currentBatchId);
      setView('proc');
    } catch (err: any) {
      alert(`Could not retry rate-limited files: ${err.message}`);
    }
  };

  // Step indicator rendering
  const stepNames: Record<ViewMode, string> = {
    auth: '1 Sign in',
    dash: '2 Upload',
    proc: '3 Reading',
    results: '4 Results',
    view: '5 Check and edit',
  };

  return (
    <div className="wrap">
      {/* Cold start waking up alert banner */}
      {isWakingUp && (
        <div
          id="cold-start-banner"
          style={{
            backgroundColor: '#fef3c7',
            borderBottom: '1px solid #fcd34d',
            color: '#92400e',
            padding: '10px 16px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: '13px',
            fontWeight: 500,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ fontSize: '16px' }}>⏳</span>
            <span>
              <strong>Waking up the server...</strong> Free tier instances sleep after 15 minutes of inactivity. Connecting now ({wakingElapsed}s / ~60s)...
            </span>
          </div>
          <span style={{ fontSize: '11px', color: '#b45309' }}>Retrying automatically</span>
        </div>
      )}

      {/* External Third-Party AI Data Transmission Warning */}
      {externalAiWarning && (
        <div
          id="external-ai-warning-banner"
          style={{
            backgroundColor: '#fee2e2',
            borderBottom: '1px solid #fca5a5',
            color: '#991b1b',
            padding: '10px 16px',
            display: 'flex',
            alignItems: 'center',
            gap: '10px',
            fontSize: '13px',
            fontWeight: 600,
          }}
        >
          <span style={{ fontSize: '16px' }}>⚠️</span>
          <span>{externalAiWarning}</span>
        </div>
      )}

      {/* Header bar matching demo */}
      <header className="bar">
        <b>Document Reader</b>
        <span className="sp"></span>
        <span
          className="worker-status-badge"
          title="Background worker and pipeline engine status"
          style={{
            fontSize: '12px',
            display: 'inline-flex',
            alignItems: 'center',
            gap: '6px',
            marginRight: '16px',
            padding: '2px 8px',
            borderRadius: '12px',
            backgroundColor: workerStatus === 'Ready' ? '#ecfdf5' : '#fffbeb',
            color: workerStatus === 'Ready' ? '#047857' : '#b45309',
            border: `1px solid ${workerStatus === 'Ready' ? '#a7f3d0' : '#fde68a'}`,
            fontWeight: 500,
          }}
        >
          <span
            style={{
              width: '7px',
              height: '7px',
              borderRadius: '50%',
              backgroundColor: workerStatus === 'Ready' ? '#10b981' : '#f59e0b',
            }}
          />
          Worker: {workerStatus}
        </span>
        <span className="who">{user ? user.email : ''}</span>
        {user && (
          <button id="out" onClick={handleLogout}>
            Sign out
          </button>
        )}
      </header>

      {/* Step indicator matching demo */}
      <ol className="steps">
        {(Object.keys(stepNames) as ViewMode[]).map((k) => (
          <li key={k} className={view === k ? 'on' : ''}>
            {stepNames[k]}
          </li>
        ))}
      </ol>

      <main id="main">
        {/* 1. AUTH SCREEN */}
        {view === 'auth' && (
          <div className="card auth">
            <h1>{authMode === 'reg' ? 'Create your account' : 'Sign in'}</h1>
            <p className="sub">
              {authMode === 'reg'
                ? 'Register once, then sign in.'
                : 'Sign in to upload and check documents.'}
            </p>
            <form onSubmit={handleAuthSubmit}>
              {authMode === 'reg' && (
                <>
                  <label className="f" htmlFor="nm">
                    Name
                  </label>
                  <input
                    id="nm"
                    name="name"
                    autoComplete="name"
                    value={authName}
                    onChange={(e) => setAuthName(e.target.value)}
                  />
                </>
              )}
              <label className="f" htmlFor="em">
                Email
              </label>
              <input
                id="em"
                name="email"
                type="email"
                autoComplete="email"
                value={authEmail}
                onChange={(e) => setAuthEmail(e.target.value)}
              />
              <label className="f" htmlFor="pw">
                Password
              </label>
              <input
                id="pw"
                name="password"
                type="password"
                autoComplete={
                  authMode === 'reg' ? 'new-password' : 'current-password'
                }
                value={authPassword}
                onChange={(e) => setAuthPassword(e.target.value)}
              />
              {authError && <div className="err">{authError}</div>}
              {authSuccess && (
                <div className="err" style={{ color: 'var(--ok-fg)' }}>
                  {authSuccess}
                </div>
              )}
              <button
                className="pri"
                style={{ width: '100%', marginTop: '6px' }}
                type="submit"
              >
                {authMode === 'reg' ? 'Register' : 'Sign in'}
              </button>
            </form>
            <p className="sub" style={{ margin: '14px 0 0', textAlign: 'center' }}>
              {authMode === 'reg' ? 'Already registered?' : 'New here?'}{' '}
              <button
                id="sw"
                className="link"
                type="button"
                onClick={() => {
                  setAuthMode(authMode === 'reg' ? 'in' : 'reg');
                  setAuthError('');
                  setAuthSuccess('');
                }}
              >
                {authMode === 'reg' ? 'Sign in' : 'Register'}
              </button>
            </p>
          </div>
        )}

        {/* 2. UPLOAD SCREEN */}
        {view === 'dash' && (
          <div>
            <h1>Upload documents</h1>
            <p className="sub">
              Add folders or files. Folders are read recursively. Each file is read from scratch.
            </p>
            <div
              className={`drop ${isDragOver ? 'drag-over' : ''}`}
              onDragOver={(e) => {
                e.preventDefault();
                setIsDragOver(true);
              }}
              onDragLeave={() => setIsDragOver(false)}
              onDrop={async (e) => {
                e.preventDefault();
                setIsDragOver(false);

                const items = e.dataTransfer.items;
                let extracted: { file: File; relativePath: string }[] = [];

                if (items && items.length > 0 && (items[0] as any).webkitGetAsEntry) {
                  for (let i = 0; i < items.length; i++) {
                    const item = items[i];
                    const entry = (item as any).webkitGetAsEntry();
                    if (entry) {
                      const res = await traverseFileSystemEntry(entry);
                      extracted.push(...res);
                    }
                  }
                } else if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                  extracted = Array.from(e.dataTransfer.files).map((f) => ({
                    file: f,
                    relativePath: (f as any).webkitRelativePath || f.name,
                  }));
                }

                processStagedFiles(extracted);
              }}
            >
              <p>Drop folders or files here, or choose them below.</p>
              <input
                type="file"
                id="file-upload-input"
                name="file_upload"
                multiple
                ref={fileInputRef}
                style={{ display: 'none' }}
                onChange={(e) => {
                  if (e.target.files && e.target.files.length > 0) {
                    const extracted = Array.from(e.target.files).map((f) => ({
                      file: f,
                      relativePath: f.webkitRelativePath || f.name,
                    }));
                    processStagedFiles(extracted);
                  }
                  e.target.value = '';
                }}
              />
              <input
                type="file"
                id="folder-upload-input"
                name="folder_upload"
                ref={folderInputRef}
                style={{ display: 'none' }}
                {...({ webkitdirectory: '', directory: '', multiple: true } as any)}
                onChange={(e) => {
                  if (e.target.files && e.target.files.length > 0) {
                    const extracted = Array.from(e.target.files).map((f) => ({
                      file: f,
                      relativePath: f.webkitRelativePath || f.name,
                    }));
                    processStagedFiles(extracted);
                  }
                  e.target.value = '';
                }}
              />
              <div style={{ display: 'flex', gap: '12px', justifyContent: 'center', marginTop: '12px' }}>
                <button
                  id="up"
                  className="pri"
                  type="button"
                  disabled={isUploading}
                  onClick={() => fileInputRef.current?.click()}
                >
                  Choose files
                </button>
                <button
                  id="choose-folder-btn"
                  className="sec"
                  type="button"
                  disabled={isUploading}
                  onClick={() => folderInputRef.current?.click()}
                >
                  Choose a folder
                </button>
              </div>
            </div>

            {/* PREVIEW BEFORE UPLOAD (Requirements 4 & 5) */}
            {showPreview && stagedFiles.length > 0 && (() => {
              const foldersCount = new Set(stagedFiles.map((f) => f.folder)).size;
              return (
                <div className="card" style={{ marginTop: '1.5rem', marginBottom: '1.5rem' }}>
                  <h2 style={{ marginTop: 0, fontSize: '1.1rem' }}>
                    {stagedFiles.length} file{stagedFiles.length === 1 ? '' : 's'} found in {foldersCount} folder{foldersCount === 1 ? '' : 's'}
                    {skippedFiles.length > 0 ? `, ${skippedFiles.length} skipped (not supported)` : ''}
                  </h2>
                  {skippedFiles.length > 0 && (
                    <div
                      className="note"
                      style={{
                        color: 'var(--warn-fg, #b45309)',
                        marginBottom: '1rem',
                        background: 'var(--warn-bg, #fef3c7)',
                        padding: '8px 12px',
                        borderRadius: '4px',
                        fontSize: '12px',
                      }}
                    >
                      <strong>Skipped files ({skippedFiles.length}):</strong>{' '}
                      {skippedFiles.map((s) => s.name).join(', ')}
                    </div>
                  )}

                  {/* Folders and their files */}
                  {Array.from(new Set(stagedFiles.map((f) => f.folder))).map((folder) => {
                    const filesInFolder = stagedFiles.filter((f) => f.folder === folder);
                    return (
                      <div
                        key={folder}
                        style={{
                          border: '1px solid var(--line)',
                          borderRadius: '6px',
                          padding: '10px 12px',
                          marginBottom: '10px',
                          background: 'var(--panel)',
                        }}
                      >
                        <div
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            marginBottom: '6px',
                          }}
                        >
                          <span style={{ fontWeight: 600, fontSize: '13px' }}>
                            📁 {folder}{' '}
                            <span className="pill" style={{ fontSize: '11px', marginLeft: '6px' }}>
                              {filesInFolder.length} file{filesInFolder.length === 1 ? '' : 's'}
                            </span>
                          </span>
                          <button
                            type="button"
                            className="sec"
                            style={{ padding: '2px 8px', fontSize: '12px', color: 'var(--bad-fg, #dc2626)' }}
                            onClick={() => removeStagedFolder(folder)}
                          >
                            Remove folder
                          </button>
                        </div>
                        <div
                          style={{
                            display: 'flex',
                            flexDirection: 'column',
                            gap: '4px',
                            maxHeight: '140px',
                            overflowY: 'auto',
                          }}
                        >
                          {filesInFolder.map((item) => (
                            <div
                              key={item.id}
                              style={{
                                display: 'flex',
                                justifyContent: 'space-between',
                                alignItems: 'center',
                                fontSize: '12px',
                                padding: '3px 6px',
                                background: 'var(--bg)',
                                borderRadius: '4px',
                              }}
                            >
                              <span
                                style={{
                                  overflow: 'hidden',
                                  textOverflow: 'ellipsis',
                                  whiteSpace: 'nowrap',
                                  maxWidth: '75%',
                                }}
                              >
                                📄 {item.file.name}{' '}
                                <span style={{ color: 'var(--muted)', fontSize: '11px' }}>
                                  ({(item.file.size / 1024).toFixed(1)} KB)
                                </span>
                              </span>
                              <button
                                type="button"
                                className="link"
                                style={{ fontSize: '12px', color: 'var(--bad-fg, #dc2626)' }}
                                onClick={() => removeStagedFile(item.id)}
                              >
                                Remove
                              </button>
                            </div>
                          ))}
                        </div>
                      </div>
                    );
                  })}

                  <div
                    style={{
                      display: 'flex',
                      gap: '12px',
                      justifyContent: 'flex-end',
                      alignItems: 'center',
                      marginTop: '16px',
                    }}
                  >
                    <button
                      type="button"
                      className="sec"
                      onClick={clearStagedFiles}
                      disabled={isUploading}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      id="start-reading-btn"
                      className="pri"
                      onClick={handleStartReading}
                      disabled={isUploading || stagedFiles.length === 0}
                      style={{ fontWeight: 600, padding: '8px 20px' }}
                    >
                      {isUploading
                        ? `Uploading ${uploadProgress?.current || 0} of ${uploadProgress?.total || stagedFiles.length}...`
                        : 'Start reading'}
                    </button>
                  </div>
                  {isUploading && uploadProgress && (
                    <div style={{ marginTop: '12px' }}>
                      <div className="prog">
                        <i
                          style={{
                            width: `${Math.round((uploadProgress.current / uploadProgress.total) * 100)}%`,
                          }}
                        ></i>
                      </div>
                      <div className="sub" style={{ marginTop: '4px' }}>
                        Uploading {uploadProgress.current} of {uploadProgress.total} ({Math.round((uploadProgress.current / uploadProgress.total) * 100)}%)
                      </div>
                    </div>
                  )}
                </div>
              );
            })()}
            <ul className="rules">
              <li>
                Every upload is read again, even if the filename or content
                matches an earlier one.
              </li>
              <li>
                The app decides the document type and finds every detail that is
                on the page.
              </li>
              <li>
                Nothing is filled in. If a detail is not on the page, it stays
                empty.
              </li>
            </ul>

            {/* Past Batches */}
            {pastBatches.length > 0 && (
              <div className="grp">
                <h2>
                  Past uploads<span>{pastBatches.length}</span>
                </h2>
                <div className="tw">
                  <table>
                    <thead>
                      <tr>
                        <th>Batch</th>
                        <th>Files</th>
                        <th>Created</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {pastBatches.map((pb) => (
                        <tr key={pb.id}>
                          <td>{pb.name}</td>
                          <td>{pb.file_count} files</td>
                          <td>
                            {pb.created_at
                              ? new Date(pb.created_at).toLocaleString()
                              : '—'}
                          </td>
                          <td>
                            <button
                              className="link"
                              onClick={() => openBatch(pb.id)}
                            >
                              Open
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* Account Backup & Render Free-Tier 30-Day Expiry Notice */}
            <div
              style={{
                marginTop: '32px',
                padding: '16px 20px',
                borderRadius: '8px',
                backgroundColor: '#f8fafc',
                border: '1px solid #e2e8f0',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: '16px',
              }}
            >
              <div style={{ maxWidth: '680px' }}>
                <div style={{ fontWeight: 600, fontSize: '14px', color: '#0f172a', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span>💾</span>
                  <span>Account Backup & Free PostgreSQL 30-Day Notice</span>
                </div>
                <div style={{ fontSize: '13px', color: '#64748b', marginTop: '4px', lineHeight: 1.4 }}>
                  Render free PostgreSQL databases expire and reset 30 days after creation. Export all your batches, documents, and reviewed fields in structured JSON and tabular CSV to keep a permanent local backup.
                </div>
              </div>
              <button
                className="sec"
                onClick={handleExportAccount}
                disabled={isExportingAccount}
                style={{
                  whiteSpace: 'nowrap',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '6px',
                  fontWeight: 500,
                  fontSize: '13px',
                }}
              >
                {isExportingAccount ? 'Exporting...' : 'Export Account Data (JSON & CSV)'}
              </button>
            </div>
          </div>
        )}

        {/* 3. READING / PROGRESS SCREEN */}
        {view === 'proc' && batch && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', flexWrap: 'wrap', gap: '0.5rem' }}>
              <h1>Reading your files</h1>
              <button
                id="clr"
                className="sec"
                type="button"
                onClick={handleClearBatch}
                style={{ padding: '0.4rem 0.85rem', fontSize: '0.85rem' }}
              >
                Clear this batch
              </button>
            </div>
            <p className="sub">
              Reading {batch.done_count} of {batch.files.length} finished
            </p>
            <div className="prog">
              <i style={{ width: `${batch.progress_pct}%` }}></i>
            </div>
            <div className="sub" style={{ margin: 0 }}>
              {batch.progress_pct}% complete
            </div>

            <div className="rows">
              {batch.files.map((f) => {
                const pillClass =
                  f.stage === 'Done'
                    ? 'ok'
                    : f.stage === 'Failed'
                    ? 'bad'
                    : f.stage === 'Waiting'
                    ? ''
                    : 'warn';
                return (
                  <div className="row" key={f.id}>
                    <span className="nm">
                      {f.name}
                      {f.dup && f.dup !== f.name && f.stage !== 'Waiting' && (
                        <div className="note">
                          Same content as {f.dup}. Read again anyway.
                        </div>
                      )}
                      {f.error && !f.error.includes('Fast Lane') && !f.error.includes('connect to text LLMs') && (
                        <div
                          className="note"
                          style={{ color: 'var(--bad-fg)' }}
                        >
                          Error: {f.error}
                        </div>
                      )}
                    </span>
                    <span className={`pill ${pillClass}`}>{f.stage}</span>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* 4. RESULTS SCREEN */}
        {view === 'results' && batch && (
          <div>
            <div className="toolbar">
              <h1 style={{ margin: 0 }}>Results</h1>
              <span className="sp"></span>
              {(() => {
                const allFolders = Array.from(
                  new Set(
                    batch.files
                      .map((f) =>
                        f.relative_path && f.relative_path.includes('/')
                          ? f.relative_path.substring(0, f.relative_path.lastIndexOf('/'))
                          : ''
                      )
                      .filter(Boolean)
                  )
                ).sort();

                if (allFolders.length === 0) return null;
                return (
                  <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginRight: '8px' }}>
                    <label htmlFor="folder-filter" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--muted)' }}>
                      Folder:
                    </label>
                    <select
                      id="folder-filter"
                      name="folder_filter"
                      value={folderFilter}
                      onChange={(e) => setFolderFilter(e.target.value)}
                      style={{
                        fontSize: '12px',
                        padding: '5px 8px',
                        borderRadius: '6px',
                        border: '1px solid var(--line)',
                        background: 'var(--panel)',
                        color: 'var(--fg)',
                      }}
                    >
                      <option value="">All folders ({batch.files.length})</option>
                      {allFolders.map((fld) => {
                        const count = batch.files.filter(
                          (f) => f.relative_path?.startsWith(fld + '/') || f.relative_path === fld
                        ).length;
                        return (
                          <option key={fld} value={fld}>
                            📁 {fld} ({count})
                          </option>
                        );
                      })}
                    </select>
                  </div>
                );
              })()}
              <button
                id="view-personal-info-btn"
                type="button"
                className="pri"
                style={{ marginRight: '8px' }}
                onClick={async () => {
                  setShowPersonalModal(true);
                  setPersonalError('');
                  setPersonalLoading(true);
                  try {
                    const res = await api.getBatchPersonalDetails(batch.id);
                    setPersonalData(res);
                  } catch (err: any) {
                    setPersonalError(err?.message || 'Failed to load personal information.');
                  } finally {
                    setPersonalLoading(false);
                  }
                }}
              >
                View Personal Information ({batch.personal_file_count ?? personalData?.files_with_personal_count ?? 0})
              </button>
              <a
                href={api.getDownloadUrl(batch.id)}
                download
                style={{ textDecoration: 'none', marginRight: '8px' }}
              >
                <button type="button">Download ZIP</button>
              </a>
              <button
                id="again"
                type="button"
                style={{ marginRight: '8px' }}
                onClick={() => {
                  loadPastBatches();
                  setView('dash');
                }}
              >
                Upload more
              </button>
              <div className="more-menu-wrap">
                <button
                  type="button"
                  onClick={() => setShowMoreMenu((prev) => !prev)}
                  aria-expanded={showMoreMenu}
                >
                  More ▾
                </button>
                {showMoreMenu && (
                  <div className="more-menu-dropdown">
                    <button
                      id="do-again-all"
                      type="button"
                      onClick={() => {
                        setShowMoreMenu(false);
                        handleDoAllAgain();
                      }}
                    >
                      Do again
                    </button>
                    <button
                      id="clr"
                      type="button"
                      onClick={() => {
                        setShowMoreMenu(false);
                        handleClearBatch();
                      }}
                    >
                      Clear this batch
                    </button>
                  </div>
                )}
              </div>
            </div>
            <p className="sub">
              {batch.files.length} files, grouped by the type the app found.
              Each table shows only the details found in that group.
              {batch.corrections_count > 0 && (
                <span>
                  {' '}
                  · Learned from {batch.corrections_count} correction
                  {batch.corrections_count > 1 ? 's' : ''}
                </span>
              )}
            </p>

            {/* Personal Information Panel */}
            {showPersonalModal && (
              <div
                role="dialog"
                aria-modal="true"
                aria-label="Personal Information"
                style={{
                  position: 'fixed',
                  inset: 0,
                  zIndex: 1000,
                  background: 'rgba(6, 12, 16, 0.78)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  padding: '20px',
                }}
                onClick={() => setShowPersonalModal(false)}
              >
                <div
                  className="card"
                  style={{
                    width: '100%',
                    maxWidth: '880px',
                    maxHeight: '86vh',
                    display: 'flex',
                    flexDirection: 'column',
                    overflow: 'hidden',
                    background: 'var(--panel)',
                    color: 'var(--fg)',
                    border: '1px solid var(--line)',
                    padding: 0,
                  }}
                  onClick={(e) => e.stopPropagation()}
                >
                  {/* Sticky Header */}
                  <div
                    style={{
                      position: 'sticky',
                      top: 0,
                      zIndex: 10,
                      background: 'var(--panel)',
                      padding: '14px 18px',
                      borderBottom: '1px solid var(--line)',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '10px',
                      flexWrap: 'wrap',
                    }}
                  >
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                      <h2 style={{ margin: 0, fontSize: '18px' }}>Personal Information</h2>
                      {personalData && (
                        <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
                          {personalData.files.filter((fl) => fl.items.length > 0).length} of {personalData.files.length} files have personal information
                        </span>
                      )}
                    </div>
                    <span className="sp"></span>
                    {personalData && (
                      <button
                        type="button"
                        className="pri"
                        onClick={() => {
                          const exportFull = window.confirm(
                            'Export full unmasked personal values in the CSV?\n\nClick OK to export full values, or Cancel to export masked values.'
                          );
                          const esc = (v: any) => {
                            const s = String(v ?? '');
                            return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
                          };
                          const rows = [['File', 'Document Type', 'Category', 'Label', 'Value', 'Page', 'Confidence']];
                          for (const fl of personalData.files) {
                            if (fl.none_found || fl.items.length === 0) {
                              rows.push([fl.file_name, fl.doc_type, '', '', 'No personal information found', '', '']);
                            } else {
                              for (const it of fl.items) {
                                const exportVal = it.is_sensitive && !exportFull ? it.masked_value : it.value;
                                rows.push([
                                  fl.file_name,
                                  fl.doc_type,
                                  it.personal_category || it.category || 'Identity',
                                  it.label || it.type,
                                  exportVal,
                                  String(it.page),
                                  `${Math.round(it.confidence * 100)}%`,
                                ]);
                              }
                            }
                          }
                          const csv = rows.map((r) => r.map(esc).join(',')).join('\n');
                          const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
                          const url = URL.createObjectURL(blob);
                          const a = document.createElement('a');
                          a.href = url;
                          a.download = `personal_information_${batch.id.slice(0, 8)}.csv`;
                          document.body.appendChild(a);
                          a.click();
                          a.remove();
                          URL.revokeObjectURL(url);
                        }}
                      >
                        Download CSV
                      </button>
                    )}
                    <button type="button" onClick={() => setShowPersonalModal(false)}>
                      Close
                    </button>
                  </div>

                  {/* Scrollable Body */}
                  <div style={{ padding: '14px 18px', overflowY: 'auto', flex: 1 }}>
                    {personalLoading && <div className="sub">Loading personal information...</div>}
                    {personalError && <div className="err">{personalError}</div>}
                    {!personalLoading && personalData && (() => {
                      const CAT_ORDER = ['Identity', 'IDs', 'Contact', 'Address', 'Financial', 'Health', 'Relationships', 'Credentials'];
                      const filesWithPersonal = personalData.files.filter((fl) => fl.items.length > 0);
                      const filesWithoutPersonal = personalData.files.filter((fl) => fl.items.length === 0);

                      return (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                          {filesWithPersonal.map((fl) => {
                            const groupedByCat: Record<string, Array<{ it: typeof fl.items[0]; idx: number }>> = {};
                            fl.items.forEach((it, idx) => {
                              const rawCat = it.personal_category || it.category || 'Identity';
                              const cat = CAT_ORDER.includes(rawCat) ? rawCat : 'Identity';
                              if (!groupedByCat[cat]) groupedByCat[cat] = [];
                              groupedByCat[cat].push({ it, idx });
                            });
                            const activeCats = CAT_ORDER.filter((c) => groupedByCat[c]?.length);

                            return (
                              <div
                                key={fl.file_id}
                                style={{
                                  border: '1px solid var(--line)',
                                  borderRadius: '8px',
                                  padding: '12px 14px',
                                  background: 'var(--bg)',
                                }}
                              >
                                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginBottom: '8px' }}>
                                  <strong style={{ fontSize: '14px' }}>{fl.file_name}</strong>
                                  <span className="pill">{fl.doc_type}</span>
                                  <span className="sp"></span>
                                  <button
                                    type="button"
                                    style={{ padding: '4px 10px', minHeight: '28px', fontSize: '12px' }}
                                    onClick={() => {
                                      setAddingForFileId(addingForFileId === fl.file_id ? null : fl.file_id);
                                      setAddLabel('');
                                      setAddValue('');
                                    }}
                                  >
                                    + Add detail
                                  </button>
                                </div>

                                {addingForFileId === fl.file_id && (
                                  <div
                                    style={{
                                      display: 'flex',
                                      gap: '8px',
                                      flexWrap: 'wrap',
                                      alignItems: 'center',
                                      marginBottom: '10px',
                                      padding: '8px',
                                      borderRadius: '6px',
                                      background: 'var(--panel)',
                                      border: '1px solid var(--line)',
                                    }}
                                  >
                                    <input
                                      type="text"
                                      placeholder="Label (e.g. Mobile Number)"
                                      value={addLabel}
                                      onChange={(e) => setAddLabel(e.target.value)}
                                      style={{ flex: '1 1 160px', padding: '6px 8px', fontSize: '13px' }}
                                    />
                                    <input
                                      type="text"
                                      placeholder="Value"
                                      value={addValue}
                                      onChange={(e) => setAddValue(e.target.value)}
                                      style={{ flex: '2 1 220px', padding: '6px 8px', fontSize: '13px' }}
                                    />
                                    <button
                                      type="button"
                                      className="pri"
                                      disabled={personalActionBusy || !addLabel.trim() || !addValue.trim()}
                                      style={{ padding: '6px 12px', minHeight: '30px', fontSize: '12px' }}
                                      onClick={async () => {
                                        if (!batch) return;
                                        setPersonalActionBusy(true);
                                        try {
                                          await api.addPersonalDetail(fl.file_id, addLabel.trim(), addValue.trim());
                                          setAddingForFileId(null);
                                          setAddLabel('');
                                          setAddValue('');
                                          await refreshPersonalAndBatch(batch.id);
                                        } catch (err: any) {
                                          setPersonalError(err?.message || 'Failed to add personal detail');
                                        } finally {
                                          setPersonalActionBusy(false);
                                        }
                                      }}
                                    >
                                      Save
                                    </button>
                                  </div>
                                )}

                                {/* Expanded card body grouped by person when multiple individuals exist */}
                                <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
                                  {(() => {
                                    const personMap: Record<string, Array<{ it: typeof fl.items[0]; idx: number }>> = {};
                                    const personOrder: string[] = [];
                                    fl.items.forEach((it, idx) => {
                                      const pName = (it.person_group || '').trim() || 'Individual';
                                      if (!personMap[pName]) {
                                        personMap[pName] = [];
                                        personOrder.push(pName);
                                      }
                                      personMap[pName].push({ it, idx });
                                    });
                                    const showPersonHeaders = personOrder.length > 1 || (personOrder.length === 1 && personOrder[0] !== 'Individual');

                                    return personOrder.map((pName) => {
                                      const pItems = personMap[pName];
                                      const pGroupedByCat: Record<string, Array<{ it: typeof fl.items[0]; idx: number }>> = {};
                                      pItems.forEach(({ it, idx }) => {
                                        const rawCat = it.personal_category || it.category || 'Identity';
                                        const cat = CAT_ORDER.includes(rawCat) ? rawCat : 'Identity';
                                        if (!pGroupedByCat[cat]) pGroupedByCat[cat] = [];
                                        pGroupedByCat[cat].push({ it, idx });
                                      });
                                      const pCats = CAT_ORDER.filter((c) => pGroupedByCat[c]?.length);

                                      return (
                                        <div
                                          key={`${fl.file_id}_person_${pName}`}
                                          style={
                                            showPersonHeaders
                                              ? { borderLeft: '2px solid var(--accent)', paddingLeft: '10px', display: 'flex', flexDirection: 'column', gap: '6px' }
                                              : { display: 'flex', flexDirection: 'column', gap: '6px' }
                                          }
                                        >
                                          {showPersonHeaders && (
                                            <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--fg)' }}>
                                              {pName}
                                            </div>
                                          )}
                                          {pCats.map((cat) => {
                                            const grpKey = `${fl.file_id}_${pName}_${cat}`;
                                            const isCollapsed = Boolean(collapsedPersonalGroups[grpKey]);
                                            return (
                                              <div key={grpKey}>
                                                <button
                                                  type="button"
                                                  onClick={() =>
                                                    setCollapsedPersonalGroups((prev) => ({
                                                      ...prev,
                                                      [grpKey]: !prev[grpKey],
                                                    }))
                                                  }
                                                  style={{
                                                    background: 'transparent',
                                                    border: 'none',
                                                    padding: '2px 0',
                                                    marginBottom: '4px',
                                                    fontSize: '11px',
                                                    fontWeight: 700,
                                                    textTransform: 'uppercase',
                                                    letterSpacing: '0.04em',
                                                    color: 'var(--muted)',
                                                    cursor: 'pointer',
                                                    display: 'flex',
                                                    alignItems: 'center',
                                                    gap: '6px',
                                                  }}
                                                >
                                                  <span>{isCollapsed ? '▸' : '▾'}</span>
                                                  <span>{cat} ({pGroupedByCat[cat].length})</span>
                                                </button>
                                                {!isCollapsed && (
                                                  <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                                                    {pGroupedByCat[cat].map(({ it, idx }) => {
                                                      const rowKey = `${fl.file_id}_${idx}`;
                                                      const isRevealed = Boolean(revealedPersonalKeys[rowKey]);
                                                      const shownVal = it.is_sensitive && !isRevealed ? it.masked_value : it.value;
                                                      const itemLabel = it.label || it.type;
                                                      const tooltip = `${fl.file_name} · Page ${it.page} · Conf ${Math.round(it.confidence * 100)}%`;
                                                      const isEditingThis =
                                                        editingOverride &&
                                                        editingOverride.fileId === fl.file_id &&
                                                        editingOverride.overrideId === it.override_id;

                                                      return (
                                                        <div
                                                          key={rowKey}
                                                          title={tooltip}
                                                          className="hover-reveal-row"
                                                          style={{
                                                            display: 'flex',
                                                            alignItems: 'center',
                                                            justifyContent: 'space-between',
                                                            gap: '10px',
                                                            padding: '5px 8px',
                                                            borderRadius: '6px',
                                                            background: 'var(--panel)',
                                                            border: '1px solid var(--line)',
                                                          }}
                                                        >
                                                          {isEditingThis ? (
                                                            <div style={{ display: 'flex', gap: '6px', flex: 1, flexWrap: 'wrap', alignItems: 'center' }}>
                                                              <input
                                                                type="text"
                                                                value={editingOverride.label}
                                                                onChange={(e) => setEditingOverride({ ...editingOverride, label: e.target.value })}
                                                                style={{ flex: '1 1 130px', padding: '4px 8px', fontSize: '12px' }}
                                                              />
                                                              <input
                                                                type="text"
                                                                value={editingOverride.value}
                                                                onChange={(e) => setEditingOverride({ ...editingOverride, value: e.target.value })}
                                                                style={{ flex: '2 1 180px', padding: '4px 8px', fontSize: '12px' }}
                                                              />
                                                              <button
                                                                type="button"
                                                                className="pri"
                                                                disabled={personalActionBusy}
                                                                style={{ padding: '4px 10px', minHeight: '26px', fontSize: '12px' }}
                                                                onClick={async () => {
                                                                  if (!batch) return;
                                                                  setPersonalActionBusy(true);
                                                                  try {
                                                                    await api.editPersonalDetail(
                                                                      editingOverride.fileId,
                                                                      editingOverride.overrideId,
                                                                      editingOverride.label.trim(),
                                                                      editingOverride.value.trim()
                                                                    );
                                                                    setEditingOverride(null);
                                                                    await refreshPersonalAndBatch(batch.id);
                                                                  } catch (err: any) {
                                                                    setPersonalError(err?.message || 'Failed to edit item');
                                                                  } finally {
                                                                    setPersonalActionBusy(false);
                                                                  }
                                                                }}
                                                              >
                                                                Save
                                                              </button>
                                                              <button
                                                                type="button"
                                                                style={{ padding: '4px 8px', minHeight: '26px', fontSize: '12px' }}
                                                                onClick={() => setEditingOverride(null)}
                                                              >
                                                                Cancel
                                                              </button>
                                                            </div>
                                                          ) : (
                                                            <>
                                                              <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: '12px', flex: 1, minWidth: 0, flexWrap: 'wrap' }}>
                                                                <span style={{ fontSize: '13px', fontWeight: 600, color: 'var(--muted)' }}>
                                                                  {itemLabel}:
                                                                </span>
                                                                <span style={{ fontFamily: it.is_sensitive ? 'monospace' : 'inherit', fontSize: '13px', overflowWrap: 'anywhere', textAlign: 'right' }}>
                                                                  {shownVal}
                                                                </span>
                                                              </div>
                                                              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0, flexWrap: 'wrap' }}>
                                                                {it.review && (
                                                                  <span
                                                                    className="pill warn"
                                                                    style={{ fontSize: '10px', padding: '1px 6px' }}
                                                                    title={it.ocr_alternative || 'Needs verification'}
                                                                  >
                                                                    Check
                                                                  </span>
                                                                )}
                                                                {it.added_by_user && (
                                                                  <span className="pill" style={{ fontSize: '10px', padding: '1px 6px' }}>
                                                                    Added by you
                                                                  </span>
                                                                )}
                                                                {it.is_sensitive && (
                                                                  <button
                                                                    type="button"
                                                                    title={isRevealed ? 'Hide value' : 'Reveal value'}
                                                                    aria-label={isRevealed ? `Hide ${itemLabel}` : `Reveal ${itemLabel}`}
                                                                    style={{ padding: '3px 8px', minHeight: '26px', fontSize: '11px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                                                                    onClick={() =>
                                                                      setRevealedPersonalKeys((prev) => ({
                                                                        ...prev,
                                                                        [rowKey]: !prev[rowKey],
                                                                      }))
                                                                    }
                                                                  >
                                                                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                                                                      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                                                                      <circle cx="12" cy="12" r="3" />
                                                                    </svg>
                                                                    <span>{isRevealed ? 'Hide' : 'Reveal'}</span>
                                                                  </button>
                                                                )}
                                                                {it.added_by_user && it.override_id && (
                                                                  <>
                                                                    <button
                                                                      type="button"
                                                                      title="Edit added detail"
                                                                      style={{ padding: '3px 8px', minHeight: '26px', fontSize: '11px' }}
                                                                      onClick={() =>
                                                                        setEditingOverride({
                                                                          fileId: fl.file_id,
                                                                          overrideId: String(it.override_id),
                                                                          label: itemLabel,
                                                                          value: it.value,
                                                                        })
                                                                      }
                                                                    >
                                                                      Edit
                                                                    </button>
                                                                    <button
                                                                      type="button"
                                                                      title="Delete added detail"
                                                                      disabled={personalActionBusy}
                                                                      style={{ padding: '3px 8px', minHeight: '26px', fontSize: '11px' }}
                                                                      onClick={async () => {
                                                                        if (!batch) return;
                                                                        setPersonalActionBusy(true);
                                                                        try {
                                                                          await api.deletePersonalDetail(fl.file_id, String(it.override_id));
                                                                          await refreshPersonalAndBatch(batch.id);
                                                                        } catch (err: any) {
                                                                          setPersonalError(err?.message || 'Failed to delete item');
                                                                        } finally {
                                                                          setPersonalActionBusy(false);
                                                                        }
                                                                      }}
                                                                    >
                                                                      Delete
                                                                    </button>
                                                                  </>
                                                                )}
                                                                <button
                                                                  type="button"
                                                                  title="Remove from personal"
                                                                  aria-label={`Remove ${itemLabel} from personal`}
                                                                  disabled={personalActionBusy}
                                                                  style={{ padding: '3px 8px', minHeight: '26px', fontSize: '11px' }}
                                                                  onClick={async () => {
                                                                    if (!batch) return;
                                                                    setPersonalActionBusy(true);
                                                                    try {
                                                                      await api.markPersonalDetail(fl.file_id, itemLabel, it.value, false, it.category || 'Other');
                                                                      await refreshPersonalAndBatch(batch.id);
                                                                    } catch (err: any) {
                                                                      setPersonalError(err?.message || 'Failed to remove from personal');
                                                                    } finally {
                                                                      setPersonalActionBusy(false);
                                                                    }
                                                                  }}
                                                                >
                                                                  Remove
                                                                </button>
                                                              </div>
                                                            </>
                                                          )}
                                                        </div>
                                                      );
                                                    })}
                                                  </div>
                                                )}
                                              </div>
                                            );
                                          })}
                                        </div>
                                      );
                                    });
                                  })()}
                                </div>
                              </div>
                            );
                          })}

                          {/* Single-line summary for files with no personal info + Add detail links */}
                          {filesWithoutPersonal.length > 0 && (
                            <div
                              style={{
                                borderTop: '1px solid var(--line)',
                                paddingTop: '10px',
                                fontSize: '13px',
                                color: 'var(--muted)',
                              }}
                            >
                              <div>
                                No personal information found in:{' '}
                                {filesWithoutPersonal.map((fl, idx) => (
                                  <span key={fl.file_id}>
                                    {idx > 0 && ', '}
                                    <strong style={{ color: 'var(--fg)' }}>{fl.file_name}</strong>{' '}
                                    <button
                                      type="button"
                                      className="link"
                                      style={{ fontSize: '12px', padding: 0 }}
                                      onClick={() => {
                                        setAddingForFileId(addingForFileId === fl.file_id ? null : fl.file_id);
                                        setAddLabel('');
                                        setAddValue('');
                                      }}
                                    >
                                      + Add detail
                                    </button>
                                  </span>
                                ))}
                              </div>

                              {filesWithoutPersonal.some((fl) => fl.file_id === addingForFileId) && (
                                <div
                                  style={{
                                    display: 'flex',
                                    gap: '8px',
                                    flexWrap: 'wrap',
                                    alignItems: 'center',
                                    marginTop: '8px',
                                    padding: '8px',
                                    borderRadius: '6px',
                                    background: 'var(--bg)',
                                    border: '1px solid var(--line)',
                                  }}
                                >
                                  <input
                                    type="text"
                                    placeholder="Label (e.g. Mobile Number)"
                                    value={addLabel}
                                    onChange={(e) => setAddLabel(e.target.value)}
                                    style={{ flex: '1 1 160px', padding: '6px 8px', fontSize: '13px' }}
                                  />
                                  <input
                                    type="text"
                                    placeholder="Value"
                                    value={addValue}
                                    onChange={(e) => setAddValue(e.target.value)}
                                    style={{ flex: '2 1 220px', padding: '6px 8px', fontSize: '13px' }}
                                  />
                                  <button
                                    type="button"
                                    className="pri"
                                    disabled={personalActionBusy || !addLabel.trim() || !addValue.trim() || !addingForFileId}
                                    style={{ padding: '6px 12px', minHeight: '30px', fontSize: '12px' }}
                                    onClick={async () => {
                                      if (!batch || !addingForFileId) return;
                                      setPersonalActionBusy(true);
                                      try {
                                        await api.addPersonalDetail(addingForFileId, addLabel.trim(), addValue.trim());
                                        setAddingForFileId(null);
                                        setAddLabel('');
                                        setAddValue('');
                                        await refreshPersonalAndBatch(batch.id);
                                      } catch (err: any) {
                                        setPersonalError(err?.message || 'Failed to add personal detail');
                                      } finally {
                                        setPersonalActionBusy(false);
                                      }
                                    }}
                                  >
                                    Save
                                  </button>
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })()}
                  </div>
                </div>
              </div>
            )}

            {/* Render groups dynamically */}
            {(() => {
              const groups: Record<string, number[]> = {};
              batch.files.forEach((f, i) => {
                const isFailed =
                  f.stage === 'Failed' ||
                  f.status === 'Failed' ||
                  f.status === 'Damaged' ||
                  f.status === 'Empty' ||
                  f.status === 'Locked' ||
                  f.status === 'check' ||
                  f.type === 'Could not read';
                const t = isFailed ? 'Could not read' : (f.type || 'Document');
                if (!groups[t]) groups[t] = [];
                groups[t].push(i);
              });

              return Object.keys(groups).map((g) => {
                const idxs = groups[g];
                const filteredIdxs = idxs.filter((i) => {
                  if (!folderFilter) return true;
                  const rel = batch.files[i].relative_path || '';
                  return rel.startsWith(folderFilter + '/') || rel === folderFilter;
                });
                if (filteredIdxs.length === 0) return null;

                return (
                  <div className="grp" key={g}>
                    <h2>
                      {g}
                      <span>{filteredIdxs.length}</span>
                    </h2>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                      {filteredIdxs.map((i) => {
                        const f = batch.files[i];
                        const pillClass =
                          f.status === 'Done'
                            ? 'ok'
                            : f.status === 'Done, check' || f.status === 'Needs check'
                            ? 'warn'
                            : 'bad';
                        const personalCount = f.personal_count ?? f.fields.filter((x) => x.is_personal).length;
                        const validTables = (f.tables || []).filter(
                          (tbl) =>
                            tbl &&
                            tbl.headers &&
                            tbl.headers.length > 0 &&
                            tbl.rows &&
                            tbl.rows.some((row) => Object.values(row).some((v) => v && String(v).trim().length > 0))
                        );

                        return (
                          <div
                            key={f.id}
                            className="card"
                            style={{
                              padding: '12px 14px',
                              border: '1px solid var(--line)',
                              borderRadius: '8px',
                              background: 'var(--panel)',
                            }}
                          >
                            {/* Card Header */}
                            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginBottom: '10px' }}>
                              <strong style={{ fontSize: '14px' }}>{f.name}</strong>
                              <span className="pill">{f.type}</span>
                              {(f.page_count || 1) > 1 && (
                                <span className="pill">{f.page_count} pages</span>
                              )}
                              <span className={`pill ${pillClass}`}>{f.status}</span>
                              {f.taking_longer && (
                                <span className="pill warn">Taking longer than expected</span>
                              )}
                              <span className="sp"></span>
                              {((f.failed_pages && f.failed_pages.length > 0) || f.taking_longer || f.status === 'Failed') && (
                                <button
                                  type="button"
                                  style={{ padding: '4px 10px', minHeight: '28px', fontSize: '12px' }}
                                  onClick={async () => {
                                    if (!batch) return;
                                    if (f.failed_pages && f.failed_pages.length > 0) {
                                      await api.retryFailedPages(f.id);
                                      await refreshPersonalAndBatch(batch.id);
                                    } else {
                                      await handleDoAgain(f.id);
                                    }
                                  }}
                                >
                                  Retry
                                </button>
                              )}
                              {f.remaining_pages && f.remaining_pages.length > 0 && (
                                <button
                                  type="button"
                                  style={{ padding: '4px 10px', minHeight: '28px', fontSize: '12px' }}
                                  onClick={async () => {
                                    if (!batch) return;
                                    await api.readRemainingPages(f.id);
                                    await refreshPersonalAndBatch(batch.id);
                                  }}
                                >
                                  Read remaining pages ({f.remaining_pages.length})
                                </button>
                              )}
                              <button
                                type="button"
                                style={{ padding: '4px 10px', minHeight: '28px', fontSize: '12px' }}
                                onClick={() => openView(i)}
                              >
                                View &amp; edit
                              </button>
                              <button
                                type="button"
                                className="pri"
                                style={{ padding: '4px 10px', minHeight: '28px', fontSize: '12px' }}
                                onClick={async () => {
                                  setShowPersonalModal(true);
                                  setPersonalError('');
                                  setPersonalLoading(true);
                                  try {
                                    const res = await api.getBatchPersonalDetails(batch.id);
                                    setPersonalData(res);
                                  } catch (err: any) {
                                    setPersonalError(err?.message || 'Failed to load personal information.');
                                  } finally {
                                    setPersonalLoading(false);
                                  }
                                }}
                              >
                                Personal info ({personalCount})
                              </button>
                            </div>

                            {f.dup && f.dup !== f.name && (
                              <div className="note" style={{ marginBottom: '6px' }}>
                                Same content as {f.dup}
                              </div>
                            )}
                            {f.error && !f.error.includes('Fast Lane') && !f.error.includes('connect to text LLMs') && (
                              <div className="note" style={{ color: 'var(--bad-fg)', marginBottom: '6px' }}>
                                {f.error.includes('0°') || f.error.toLowerCase().includes('contrast') || f.error.toLowerCase().includes('readable text')
                                  ? 'No readable text found on this page. It may be blank.'
                                  : f.error}
                              </div>
                            )}

                            {/* Clean two-column list (label left, value right, no horizontal scrolling) */}
                            {f.fields.length === 0 ? (
                              <div style={{ fontSize: '12px', color: 'var(--muted)' }}>No key details extracted</div>
                            ) : (
                              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                                {f.fields.map((fld, fIdx) => {
                                  const lbl = fld.label || 'Field';
                                  const val = fld.value || '';
                                  const tooltip = `${f.name} · Page ${fld.page || 1} · Conf ${Math.round((fld.conf ?? 0.9) * 100)}%`;
                                  return (
                                    <div
                                      key={fld.id || `${f.id}_${fIdx}`}
                                      title={tooltip}
                                      className="hover-reveal-row"
                                      style={{
                                        display: 'grid',
                                        gridTemplateColumns: 'minmax(120px, 34%) 1fr auto',
                                        alignItems: 'center',
                                        gap: '10px',
                                        padding: '5px 8px',
                                        borderRadius: '6px',
                                        background: 'var(--bg)',
                                        border: '1px solid var(--line)',
                                      }}
                                    >
                                      <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--muted)', overflowWrap: 'anywhere' }}>
                                        {lbl}
                                      </span>
                                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: '6px', flexWrap: 'wrap', minWidth: 0 }}>
                                        <span style={{ fontSize: '13px', overflowWrap: 'anywhere', textAlign: 'right' }}>{val}</span>
                                        {fld.is_personal && (
                                          <span className="pill ok" style={{ fontSize: '10px', padding: '1px 6px' }}>
                                            Personal
                                          </span>
                                        )}
                                        {fld.added_by_app && (
                                          <span className="pill" style={{ fontSize: '10px', padding: '1px 6px' }}>
                                            added by the app
                                          </span>
                                        )}
                                        {fld.added_by_user && (
                                          <span className="pill" style={{ fontSize: '10px', padding: '1px 6px' }}>
                                            Added by you
                                          </span>
                                        )}
                                      </div>
                                      <button
                                        type="button"
                                        className="hover-action"
                                        disabled={personalActionBusy}
                                        title={fld.is_personal ? 'Remove from personal' : 'Mark as personal'}
                                        aria-label={fld.is_personal ? `Remove ${lbl} from personal` : `Mark ${lbl} as personal`}
                                        style={{
                                          padding: '2px 6px',
                                          minHeight: '24px',
                                          fontSize: '13px',
                                          background: 'transparent',
                                          border: 'none',
                                          color: fld.is_personal ? 'var(--accent)' : 'var(--muted)',
                                          cursor: 'pointer',
                                        }}
                                        onClick={async () => {
                                          setPersonalActionBusy(true);
                                          try {
                                            await api.markPersonalDetail(f.id, lbl, val, !fld.is_personal);
                                            await refreshPersonalAndBatch(batch.id);
                                          } catch (err: any) {
                                            setPersonalError(err?.message || 'Failed to update personal status');
                                          } finally {
                                            setPersonalActionBusy(false);
                                          }
                                        }}
                                      >
                                        👤
                                      </button>
                                    </div>
                                  );
                                })}
                              </div>
                            )}

                            {/* Line items / entries as a small table inside the card */}
                            {validTables.length > 0 && (
                              <div style={{ marginTop: '10px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                                {validTables.map((tbl, tIdx) => (
                                  <div key={tIdx} style={{ overflowX: 'auto', border: '1px solid var(--line)', borderRadius: '6px' }}>
                                    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                                      <thead>
                                        <tr style={{ background: 'var(--bg)' }}>
                                          {tbl.headers.map((h, hIdx) => (
                                            <th key={hIdx} style={{ textAlign: 'left', padding: '5px 8px', borderBottom: '1px solid var(--line)', color: 'var(--muted)' }}>
                                              {h}
                                            </th>
                                          ))}
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {tbl.rows.map((row, rIdx) => (
                                          <tr key={rIdx}>
                                            {tbl.headers.map((h, cIdx) => (
                                              <td key={cIdx} style={{ padding: '4px 8px', borderBottom: '1px solid var(--line)' }}>
                                                {row[h] ?? ''}
                                              </td>
                                            ))}
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              });
            })()}

            <p className="cap">
              "Done, check" means at least one value was read with low
              confidence. Click View to compare it with the original page.
            </p>
          </div>
        )}

        {/* 5. VIEW / EDIT SCREEN */}
        {view === 'view' && batch && batch.files[activeFileIndex] && (
          <div>
            {(() => {
              const f = batch.files[activeFileIndex];
              return (
                <div>
                  <div className="toolbar">
                    <button id="bk" onClick={() => setView('results')}>
                      Back to results
                    </button>
                    <button
                      id="do-again-view"
                      style={{
                        marginLeft: '8px',
                        backgroundColor: '#0284c7',
                        color: '#ffffff',
                        fontWeight: 600,
                      }}
                      onClick={() => handleDoAgain(f.id)}
                      title="Re-run AI extraction for this document"
                    >
                      🔄 Do again
                    </button>
                    <span className="sp"></span>
                    <button
                      id="pv"
                      disabled={activeFileIndex === 0}
                      onClick={() => navFile(activeFileIndex - 1)}
                    >
                      Previous
                    </button>
                    <span>
                      {activeFileIndex + 1} of {batch.files.length}
                    </span>
                    <button
                      id="nx"
                      disabled={activeFileIndex === batch.files.length - 1}
                      onClick={() => navFile(activeFileIndex + 1)}
                    >
                      Next
                    </button>
                  </div>

                  <h1 style={{ overflowWrap: 'anywhere' }}>{f.name}</h1>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap', margin: '6px 0 16px 0' }}>
                    <div style={{ fontSize: '14px', color: 'var(--text-sub)' }}>
                      <strong>Document Type:</strong>
                    </div>
                    <select
                      id="doc-type-select"
                      name="doc_type"
                      value={f.type || 'General document'}
                      onChange={(e) => handleUpdateDocType(f.id, e.target.value)}
                      style={{
                        padding: '4px 10px',
                        borderRadius: '6px',
                        border: '1px solid var(--border-color)',
                        background: 'var(--card-bg)',
                        color: 'var(--text-color)',
                        fontWeight: 600,
                        fontSize: '14px',
                        cursor: 'pointer'
                      }}
                    >
                      {[
                        "Invoice",
                        "Receipt",
                        "Contract / Agreement",
                        "Letter / Correspondence",
                        "Meeting Notes",
                        "Memo",
                        "Form",
                        "ID Document",
                        "Bank Statement",
                        "Report",
                        "Resume / CV",
                        "Medical Report",
                        "Purchase Order",
                        "Utility Bill",
                        "General document"
                      ].map((t) => (
                        <option key={t} value={t}>{t}</option>
                      ))}
                    </select>

                    {((f as any).type_confidence != null || (f as any).best_guess?.score != null) && (
                      <span className="badge" style={{ fontSize: '12px', background: 'var(--badge-bg, rgba(59,130,246,0.1))', color: 'var(--badge-color, #2563eb)', padding: '2px 8px', borderRadius: '4px' }}>
                        {Math.round(((f as any).type_confidence || (f as any).best_guess?.score || 0.95) * 100)}% match
                      </span>
                    )}

                    {((f as any).second_guess?.type || (f as any).top_candidates?.[1]?.type) && (
                      <span style={{ fontSize: '13px', color: 'var(--text-sub)' }}>
                        (2nd guess: {(f as any).second_guess?.type || (f as any).top_candidates?.[1]?.type} {Math.round(((f as any).second_guess?.score || (f as any).top_candidates?.[1]?.score || 0) * 100)}%)
                      </span>
                    )}

                    {f.status === 'Done, check' && (
                      <span style={{ fontSize: '12px', color: 'var(--warn-fg)', background: 'var(--warn-bg)', padding: '2px 8px', borderRadius: '4px' }}>
                        Review Needed
                      </span>
                    )}

                    {f.dup && f.dup !== f.name && (
                      <span style={{ fontSize: '13px', color: 'var(--text-sub)' }}>
                        Same content as {f.dup}, read again.
                      </span>
                    )}
                  </div>

                  {f.error && f.error.includes('password') && (
                    <div className="card" style={{ marginBottom: '16px', background: 'var(--warn-bg)', borderColor: 'var(--warn-fg)' }}>
                      <h2 style={{ color: 'var(--warn-fg)', margin: '0 0 6px 0' }}>This file is password protected.</h2>
                      <p className="sub" style={{ margin: '0 0 10px 0' }}>Enter the document password to unlock and read all pages.</p>
                      <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                        <input
                          id="unlock-password"
                          name="unlock_password"
                          type="password"
                          placeholder="Password"
                          value={unlockPassword}
                          onChange={(e) => setUnlockPassword(e.target.value)}
                          style={{ maxWidth: '280px' }}
                        />
                        <button
                          className="pri"
                          type="button"
                          disabled={isUnlocking}
                          onClick={() => handleUnlockFile(f.id)}
                        >
                          {isUnlocking ? 'Unlocking...' : 'Unlock'}
                        </button>
                      </div>
                      {unlockError && <div className="err" style={{ marginTop: '8px' }}>{unlockError}</div>}
                    </div>
                  )}

                  <div className="split">
                    {/* Left Panel: Real Document Page Image with BBox Highlight and Zoom Controls */}
                    <div className="paperbox" key={f.id}>
                      <div style={{ display: 'flex', gap: '8px', alignItems: 'center', marginBottom: '8px', flexWrap: 'wrap' }}>
                        <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--muted)' }}>Zoom:</span>
                        <button
                          type="button"
                          className="btn"
                          style={{ padding: '2px 8px', fontSize: '13px' }}
                          onClick={() => setZoomLevel((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))}
                          title="Zoom out"
                        >
                          −
                        </button>
                        <span style={{ fontSize: '12px', minWidth: '40px', textAlign: 'center' }}>
                          {Math.round(zoomLevel * 100)}%
                        </span>
                        <button
                          type="button"
                          className="btn"
                          style={{ padding: '2px 8px', fontSize: '13px' }}
                          onClick={() => setZoomLevel((z) => Math.min(3.0, Number((z + 0.25).toFixed(2))))}
                          title="Zoom in"
                        >
                          +
                        </button>
                        <button
                          type="button"
                          className="btn"
                          style={{ padding: '2px 8px', fontSize: '12px' }}
                          onClick={() => setZoomLevel(1.0)}
                        >
                          Reset
                        </button>
                        <span style={{ marginLeft: 'auto', fontSize: '11px', color: 'var(--muted)' }} title={f.name}>
                          {f.name}
                        </span>
                      </div>
                      <div
                        className="paper-viewer"
                        style={{ position: 'relative', overflow: 'auto', maxHeight: '75vh' }}
                        onMouseUp={() => {
                          const sel = window.getSelection()?.toString().trim();
                          if (sel && activeDetailIdx !== null) {
                            updateDraft(activeDetailIdx, 'value', sel);
                            setSavedToast(`Filled selected text into active detail.`);
                            setTimeout(() => setSavedToast(''), 3000);
                          }
                        }}
                      >
                        {previewLoading && (
                          <div style={{ padding: '48px 16px', color: 'var(--muted)', fontSize: '13px' }}>
                            Loading preview for {f.name}...
                          </div>
                        )}
                        {!previewLoading && previewError && (
                          <div style={{ padding: '48px 16px', color: 'var(--muted)', fontSize: '13px', display: 'flex', flexDirection: 'column', gap: '8px', alignItems: 'center' }}>
                            <div>Preview failed for {f.name}: {previewError}</div>
                            <button type="button" className="btn" onClick={() => setPreviewRetryNonce((n) => n + 1)}>
                              Retry
                            </button>
                          </div>
                        )}
                        {!previewLoading && !previewError && previewObjectUrl && (
                          <div style={{ position: 'relative', transform: `scale(${zoomLevel})`, transformOrigin: 'top left', display: 'inline-block', width: '100%' }}>
                            <img
                              key={`${f.id}-${previewPage}`}
                              src={previewObjectUrl}
                              alt={`Original document ${f.name} page ${previewPage}`}
                              style={{ display: 'block', width: '100%', height: 'auto' }}
                              onError={() => {
                                console.error('Preview image decode failed for', f.name);
                                setPreviewError('Preview failed');
                              }}
                            />
                            {highlightedBbox && (
                              <div
                                className="highlight-box"
                                style={{
                                  top: `${highlightedBbox[0] / 10}%`,
                                  left: `${highlightedBbox[1] / 10}%`,
                                  height: `${Math.max(0.6, (highlightedBbox[2] - highlightedBbox[0]) / 10)}%`,
                                  width: `${Math.max(1.0, (highlightedBbox[3] - highlightedBbox[1]) / 10)}%`,
                                }}
                                title="Detail location on page"
                              />
                            )}
                          </div>
                        )}
                      </div>
                      <div className="cap">
                        {(f.page_count || 1) > 1 && (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginBottom: '8px' }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                              <button
                                type="button"
                                disabled={previewPage <= 1}
                                style={{ padding: '3px 9px', minHeight: '26px', fontSize: '12px' }}
                                onClick={() => setPreviewPage((p) => Math.max(1, p - 1))}
                              >
                                Previous
                              </button>
                              <span style={{ fontSize: '12px', fontWeight: 600 }}>
                                Page {previewPage} of {f.page_count || 1}
                              </span>
                              <button
                                type="button"
                                disabled={previewPage >= (f.page_count || 1)}
                                style={{ padding: '3px 9px', minHeight: '26px', fontSize: '12px' }}
                                onClick={() => setPreviewPage((p) => Math.min(f.page_count || 1, p + 1))}
                              >
                                Next
                              </button>
                            </div>
                            <div style={{ display: 'flex', gap: '4px', overflowX: 'auto', paddingBottom: '4px' }}>
                              {Array.from({ length: Math.min(f.page_count || 1, 20) }, (_, idx) => idx + 1).map((pNum) => (
                                <button
                                  key={pNum}
                                  type="button"
                                  onClick={() => setPreviewPage(pNum)}
                                  title={`Jump to page ${pNum}`}
                                    style={{
                                      padding: '4px 8px',
                                      borderRadius: '4px',
                                      border: previewPage === pNum ? '2px solid var(--accent)' : '1px solid var(--line)',
                                      background: previewPage === pNum ? 'var(--accent)' : 'var(--bg)',
                                      color: previewPage === pNum ? '#fff' : 'var(--fg)',
                                      fontSize: '11px',
                                      fontWeight: 600,
                                      cursor: 'pointer',
                                      flexShrink: 0,
                                    }}
                                  >
                                    P{pNum}
                                  </button>
                              ))}
                            </div>
                          </div>
                        )}
                        Original page. Page condition detected: {f.cond}.
                        {highlightedBbox && <span> · Highlighting selected detail</span>}
                        <span style={{ display: 'block', fontSize: '11px', color: 'var(--muted)', marginTop: '2px' }}>
                          💡 Tip: Select any text on page to fill into the active field. Use `[` and `]` to navigate files, `Enter` to accept suggestions, `Delete` to remove.
                        </span>
                      </div>
                    </div>

                    {/* Right Panel: Review Screen with Details and Raw Text Tab */}
                    <div className="card details-panel-container">
                      {/* Top Header: "Details found" + Tab Navigation + View Toggle + Copy JSON */}
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px', flexWrap: 'wrap', gap: '8px' }}>
                        <div>
                          <h2 style={{ margin: 0, fontSize: '18px', fontWeight: 700, color: 'var(--fg)' }}>
                            Details found
                          </h2>
                          <span style={{ fontSize: '12px', color: 'var(--muted)' }}>
                            {draftFields.length} {draftFields.length === 1 ? 'detail' : 'details'} extracted
                          </span>
                        </div>
                        <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                          <div style={{ display: 'inline-flex', borderRadius: '6px', border: '1px solid var(--border)', overflow: 'hidden' }}>
                            <button
                              type="button"
                              className={`btn ${activeTab === 'details' ? 'pri' : ''}`}
                              style={{ padding: '3px 10px', fontSize: '12px', border: 'none', borderRadius: 0 }}
                              onClick={() => setActiveTab('details')}
                            >
                              Fields ({draftFields.length})
                            </button>
                            <button
                              type="button"
                              className={`btn ${activeTab === 'raw_text' ? 'pri' : ''}`}
                              style={{ padding: '3px 10px', fontSize: '12px', border: 'none', borderRadius: 0 }}
                              onClick={() => setActiveTab('raw_text')}
                            >
                              Page text
                            </button>
                          </div>

                          {activeTab === 'details' && (
                            <button
                              type="button"
                              className="btn"
                              style={{ padding: '3px 8px', fontSize: '12px' }}
                              onClick={() => setDetailsViewMode((m) => m === 'row' ? 'table' : 'row')}
                              title="Switch between standard row view and compact 2-column table view"
                            >
                              {detailsViewMode === 'row' ? '⊞ Table view' : '☰ Row view'}
                            </button>
                          )}

                          <button
                            type="button"
                            className="btn"
                            style={{ padding: '3px 8px', fontSize: '12px' }}
                            onClick={() => {
                              const jsonOutput = {
                                document_kind: f.type || 'General document',
                                type: f.type || 'General document',
                                type_explanation: (f as any).type_explanation || '',
                                fields: draftFields.map((d, dIdx) => ({
                                  section: d.section || 'Overview',
                                  label: d.label,
                                  value: d.value,
                                  structure_type: d.structure_type || 'label_value_pair',
                                  order: d.reading_order || d.order || (dIdx + 1),
                                  confidence: d.conf ?? 1.0,
                                  page: d.page ?? 1,
                                })),
                              };
                              navigator.clipboard.writeText(JSON.stringify(jsonOutput, null, 2));
                              setSavedToast('JSON Copied!');
                              setTimeout(() => setSavedToast(''), 3000);
                            }}
                          >
                            📋 Copy JSON
                          </button>
                        </div>
                      </div>

                      {activeTab === 'raw_text' ? (
                        <div className="raw-text-container" style={{ background: 'var(--card)', border: '1px solid var(--border)', borderRadius: '6px', padding: '14px' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                            <span style={{ fontSize: '13px', fontWeight: 600, color: 'var(--muted)' }}>Exact Page Text (OCR)</span>
                            <button
                              type="button"
                              className="btn"
                              style={{ padding: '3px 10px', fontSize: '12px' }}
                              onClick={() => {
                                const allTxt = (f.raw_text_by_page && Object.values(f.raw_text_by_page).join('\n\n')) || f.raw_text || (f as any).full_text || '';
                                navigator.clipboard.writeText(allTxt);
                                setSavedToast('Copied all text to clipboard');
                                setTimeout(() => setSavedToast(''), 3000);
                              }}
                            >
                              📋 Copy all text
                            </button>
                          </div>
                          {f.raw_text_by_page && Object.keys(f.raw_text_by_page).length > 0 ? (
                            Object.entries(f.raw_text_by_page).map(([pg, txt]) => (
                              <div key={pg} style={{ marginBottom: '16px' }}>
                                <h4 style={{ margin: '0 0 6px 0', color: 'var(--muted)', fontSize: '12px' }}>Page {pg}</h4>
                                <pre style={{ background: 'var(--panel)', padding: '10px', borderRadius: '4px', whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: '12px', lineHeight: '1.4' }}>
                                  {txt}
                                </pre>
                              </div>
                            ))
                          ) : (
                            <pre style={{ background: 'var(--panel)', padding: '10px', borderRadius: '4px', whiteSpace: 'pre-wrap', fontSize: '12px' }}>
                              {f.raw_text || (f as any).full_text || 'No raw text recorded for this document.'}
                            </pre>
                          )}
                        </div>
                      ) : (
                        <div>
                          {(() => {
                            const renderFieldRow = (x: FieldItem, i: number, isMore: boolean = false) => {
                              const confPct = Math.round((x.conf ?? 1.0) * 100);
                              const isNotFound = !x.value || !x.value.trim();
                              const isHead = x.structure_type === 'section_heading' || x.structure_type === 'heading';
                              const isListItem = x.structure_type === 'list_item';
                              const isPara = x.structure_type === 'paragraph';
                              const isUnsure = !isHead && !isListItem && !isPara && ((x.conf ?? 1.0) < 0.85 || (x.val_conf ?? 1.0) < 0.85 || !x.label || (x.lbl_conf ?? 1.0) < 0.85 || x.hint === 'needs label');
                              const isRowEdited = Boolean(
                                x.is_edited ||
                                x.src === 'edited' ||
                                (x.orig !== undefined && x.value !== x.orig) ||
                                (x.orig_label !== undefined && x.label !== x.orig_label)
                              );
                              // Rule D: Never "needs label" for a heading, list item, or paragraph
                              const needsLabel = !isHead && !isListItem && !isPara && !x.label && (x.hint === 'needs label' || (x.lbl_conf ?? 1.0) < 0.85);

                              let valueBorderStyle: React.CSSProperties = {};
                              if (isNotFound) {
                                valueBorderStyle = { border: '1px dashed #ef4444', background: 'rgba(239, 68, 68, 0.05)' };
                              } else if (isUnsure) {
                                valueBorderStyle = { border: '1px solid #f59e0b', boxShadow: '0 0 0 1px #f59e0b', background: 'rgba(245, 158, 11, 0.03)' };
                              }

                              const isRowExpanded = Boolean(expandedRowMeta[i]);
                              const isSensitive = Boolean(x.is_sensitive);
                              const isUnmasked = true; // Rule 5: NO MASKING ANYWHERE - show every value in full
                              const displayValue = x.value;

                              // Structure B1: Section Heading
                              if (isHead) {
                                return (
                                  <div
                                    className={`fr-row fr-heading-row ${activeDetailIdx === i ? 'active-detail' : ''}`}
                                    key={i}
                                    onClick={() => handleDetailClick(i, x.bbox)}
                                    style={{
                                      marginTop: i > 0 ? '18px' : '4px',
                                      marginBottom: '8px',
                                      borderLeft: '4px solid #0d9488',
                                      background: 'rgba(13, 148, 136, 0.06)',
                                      padding: '8px 12px',
                                      borderRadius: '4px',
                                    }}
                                  >
                                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%', gap: '8px' }}>
                                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flex: 1 }}>
                                        <span style={{ fontSize: '11px', textTransform: 'uppercase', letterSpacing: '0.05em', fontWeight: 700, color: '#0d9488', background: 'rgba(13, 148, 136, 0.15)', padding: '2px 6px', borderRadius: '3px' }}>
                                          Section
                                        </span>
                                        <input
                                          type="text"
                                          className="fr-value-area"
                                          style={{ fontWeight: 700, fontSize: '15px', color: 'var(--fg)', background: 'transparent', border: 'none', flex: 1, padding: '2px 4px' }}
                                          value={displayValue}
                                          onChange={(e) => updateDraft(i, 'value', e.target.value)}
                                          placeholder="Section Heading"
                                          aria-label={`Section Heading ${i + 1}`}
                                        />
                                      </div>
                                      <div className="fr-col-actions">
                                        <button
                                          type="button"
                                          className="btn-not-field"
                                          onClick={(e) => { e.stopPropagation(); removeDraftRow(i); }}
                                          title="Remove heading"
                                        >
                                          ✕
                                        </button>
                                      </div>
                                    </div>
                                    <div className="fr-meta-under" style={{ marginTop: '3px' }}>
                                      <span>Page {x.page || 1}</span>
                                      {x.section && <span>• Section: {x.section}</span>}
                                    </div>
                                  </div>
                                );
                              }

                              // Structure B2: List Item (Numbered or Bulleted)
                              if (isListItem) {
                                return (
                                  <div
                                    className={`fr-row fr-list-row ${activeDetailIdx === i ? 'active-detail' : ''}`}
                                    key={i}
                                    onClick={() => handleDetailClick(i, x.bbox)}
                                    style={{ paddingLeft: '10px', marginBottom: '4px' }}
                                  >
                                    <div className="fr-row-main" style={{ display: 'flex', alignItems: 'flex-start', width: '100%' }}>
                                      <textarea
                                        className="fr-value-area"
                                        rows={Math.max(1, Math.ceil((displayValue || '').length / 65))}
                                        value={displayValue}
                                        onChange={(e) => updateDraft(i, 'value', e.target.value)}
                                        placeholder="List item text"
                                        aria-label={`List item ${i + 1}`}
                                        style={{
                                          ...valueBorderStyle,
                                          width: '100%',
                                          fontSize: '13px',
                                          lineHeight: '1.45',
                                        }}
                                      />
                                      <div className="fr-col-actions" style={{ marginLeft: '8px' }}>
                                        <button
                                          type="button"
                                          className="btn-not-field"
                                          onClick={(e) => { e.stopPropagation(); removeDraftRow(i); }}
                                          title="Remove item"
                                        >
                                          ✕
                                        </button>
                                      </div>
                                    </div>
                                    <div className="fr-meta-under">
                                      <span>Page {x.page || 1}</span>
                                      <span>•</span>
                                      <span>List Item</span>
                                      {x.section && <span>• {x.section}</span>}
                                    </div>
                                  </div>
                                );
                              }

                              // Structure B3: Paragraph text
                              if (isPara) {
                                return (
                                  <div
                                    className={`fr-row fr-para-row ${activeDetailIdx === i ? 'active-detail' : ''}`}
                                    key={i}
                                    onClick={() => handleDetailClick(i, x.bbox)}
                                    style={{ marginBottom: '6px' }}
                                  >
                                    <div className="fr-row-main" style={{ width: '100%' }}>
                                      <textarea
                                        className="fr-value-area"
                                        rows={Math.max(1, Math.ceil((displayValue || '').length / 65))}
                                        value={displayValue}
                                        onChange={(e) => updateDraft(i, 'value', e.target.value)}
                                        placeholder="Paragraph text"
                                        aria-label={`Paragraph text ${i + 1}`}
                                        style={{
                                          ...valueBorderStyle,
                                          width: '100%',
                                          fontSize: '13px',
                                          lineHeight: '1.5',
                                        }}
                                      />
                                      <div className="fr-col-actions" style={{ marginLeft: '8px' }}>
                                        <button
                                          type="button"
                                          className="btn-not-field"
                                          onClick={(e) => { e.stopPropagation(); removeDraftRow(i); }}
                                          title="Remove paragraph"
                                        >
                                          ✕
                                        </button>
                                      </div>
                                    </div>
                                    <div className="fr-meta-under">
                                      <span>Page {x.page || 1}</span>
                                      <span>•</span>
                                      <span>Text</span>
                                      {x.section && <span>• {x.section}</span>}
                                    </div>
                                  </div>
                                );
                              }

                              // Structure B4: Label-Value Pair & List Pair (Same line, two aligned columns)
                              return (
                                <div
                                  className={`fr-row ${activeDetailIdx === i ? 'active-detail' : ''}`}
                                  key={i}
                                  title={`Page ${x.page || 1} · Conf ${confPct}%${x.section ? ` · ${x.section}` : ''}`}
                                  onClick={() => handleDetailClick(i, x.bbox)}
                                >
                                  {/* Part 1: Label on left (~33%), Value on right, aligned columns on same line */}
                                  <div className="fr-row-main">
                                    {/* Left Column: Fixed-width column for label (about a third), muted text */}
                                    <div className="fr-col-label">
                                      <input
                                        type="text"
                                        className="fr-label-input"
                                        list="doc-label-suggestions"
                                        value={x.label}
                                        onChange={(e) => updateDraft(i, 'label', e.target.value)}
                                        placeholder={needsLabel ? 'needs label' : 'Add label'}
                                        aria-label={`Label for row ${i + 1}`}
                                      />
                                    </div>

                                    {/* Right Column: Value fills the rest of row, editable, wraps */}
                                    <div className="fr-col-value">
                                      <textarea
                                        className="fr-value-area"
                                        rows={1}
                                        value={displayValue}
                                        readOnly={isSensitive && !isUnmasked}
                                        onChange={(e) => {
                                          e.target.style.height = 'auto';
                                          e.target.style.height = `${e.target.scrollHeight}px`;
                                          updateDraft(i, 'value', e.target.value);
                                        }}
                                        placeholder="Value"
                                        aria-label={`Value for ${x.label || 'detail'}`}
                                        style={{
                                          ...valueBorderStyle,
                                          fontFamily: isSensitive && !isUnmasked ? 'monospace' : 'inherit',
                                        }}
                                      />

                                      {/* Controls: Check badge (clickable to highlight preview), Personal badge, Reveal/Hide, Mark personal, Delete */}
                                      <div className="fr-col-actions">
                                        {(((x.conf ?? 1.0) < 0.85) || Boolean((x as any).review)) && (
                                          <button
                                            type="button"
                                            className="pill warn"
                                            style={{ fontSize: '10px', padding: '2px 7px', cursor: 'pointer', border: 'none' }}
                                            title={(x as any).check_reason || (x as any).ocr_alternative || `Low confidence (${confPct}%)`}
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              handleDetailClick(i, x.bbox);
                                            }}
                                          >
                                            Check: {(x as any).check_reason || (x as any).ocr_alternative || `Low confidence (${confPct}%)`}
                                          </button>
                                        )}
                                        {x.is_personal && (
                                          <span className="pill ok" style={{ fontSize: '10px', padding: '1px 6px' }}>
                                            Personal
                                          </span>
                                        )}
                                        {isSensitive && (
                                          <button
                                            type="button"
                                            className="btn"
                                            style={{ fontSize: '11px', padding: '3px 7px' }}
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              setUnmaskedFieldIndices(prev => ({ ...prev, [i]: !prev[i] }));
                                            }}
                                            title={isUnmasked ? 'Mask sensitive data' : 'Unmask sensitive data'}
                                          >
                                            {isUnmasked ? 'Hide' : 'Reveal'}
                                          </button>
                                        )}

                                        <button
                                          type="button"
                                          className="btn"
                                          style={{ fontSize: '11px', padding: '3px 7px' }}
                                          onClick={async (e) => {
                                            e.stopPropagation();
                                            const nextPersonal = !x.is_personal;
                                            updateDraft(i, 'is_personal', nextPersonal);
                                            try {
                                              await api.markPersonalDetail(f.id, x.label, x.value, nextPersonal);
                                              if (batch?.id) await refreshPersonalAndBatch(batch.id);
                                            } catch {}
                                          }}
                                        >
                                          {x.is_personal ? 'Unmark personal' : 'Mark personal'}
                                        </button>

                                        <button
                                          type="button"
                                          className="btn-not-field"
                                          style={{ fontSize: '11px', padding: '3px 7px', width: 'auto' }}
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            removeDraftRow(i);
                                          }}
                                          title="Delete detail"
                                          aria-label={`Delete detail: ${x.label || 'row'}`}
                                        >
                                          Delete
                                        </button>
                                      </div>
                                    </div>
                                  </div>

                                  {/* Detailed classification meta if user expands */}
                                  {isRowExpanded && (
                                    <div
                                      style={{
                                        marginLeft: 'calc(32% + 12px)',
                                        marginTop: '4px',
                                        padding: '4px 8px',
                                        background: 'rgba(0, 0, 0, 0.03)',
                                        borderRadius: '4px',
                                        display: 'flex',
                                        gap: '8px',
                                        alignItems: 'center',
                                        flexWrap: 'wrap',
                                        fontSize: '11px',
                                        color: 'var(--muted)',
                                      }}
                                    >
                                      <span className="fr-meta-type-tag">
                                        {STRUCTURE_TYPES.find(st => st.value === x.structure_type)?.label || x.structure_type || 'Label-Value'}
                                      </span>
                                      <span>Source: {x.src === 'ocr' ? 'OCR' : (x.src || 'OCR')}</span>
                                      {x.grounding_span && (
                                        <span>📍 Grounded</span>
                                      )}
                                      <select
                                        value={x.structure_type || 'label_value_pair'}
                                        onChange={(e) => {
                                          e.stopPropagation();
                                          handleReclassifyRegion(f.id, x.region_id || `region_${i}`, e.target.value, i);
                                        }}
                                        style={{
                                          fontSize: '10px',
                                          padding: '1px 4px',
                                          borderRadius: '3px',
                                          border: '1px solid var(--border)',
                                          background: 'var(--panel)',
                                          color: 'var(--fg)',
                                          marginLeft: 'auto'
                                        }}
                                        title="Change structure type"
                                      >
                                        {STRUCTURE_TYPES.map((st) => (
                                          <option key={st.value} value={st.value}>{st.label}</option>
                                        ))}
                                      </select>
                                    </div>
                                  )}
                                </div>
                              );
                            };

                            const handleCopyJson = () => {
                              const jsonOutput = {
                                document_kind: f.type || 'Unknown',
                                type: f.type || 'Unknown',
                                type_confidence: (f as any).type_confidence ?? 0.92,
                                top_candidates: (f as any).top_candidates || [{ type: f.type || 'Unknown', score: 0.92 }],
                                summary: f.document_summary || null,
                                tags: f.tags || [],
                                page_conditions: (f as any).page_conditions || [{ page: 1, condition: f.cond || 'clean' }],
                                logical_documents: (f as any).logical_documents || [{ document_index: 1, start_page: 1, end_page: 1, type: f.type || 'Unknown', confidence: 0.92 }],
                                fields: draftFields.map((d) => ({
                                  label: d.label,
                                  value: d.value,
                                  confidence: d.conf ?? 1.0,
                                  val_conf: d.val_conf,
                                  lbl_conf: d.lbl_conf,
                                  page: d.page ?? 1,
                                  source: d.src,
                                  grounding_span: d.grounding_span,
                                })),
                                table_rows: (f as any).table_rows || [],
                                sensitive_findings: (f as any).sensitive_findings || [],
                                detectors_run: 11,
                                routing: {
                                  destination: (f as any).destination || (f.type ? `${f.type.toUpperCase()}_PROCESSING_SYSTEM` : 'MANUAL_TRIAGE_QUEUE'),
                                  is_restricted: (f as any).is_restricted || false,
                                },
                                needs_review: draftFields.some((x) => (x.conf ?? 1.0) < 0.85) || f.type === 'Unknown' || f.type === 'unknown',
                                review_reasons: (f as any).review_reasons || [],
                                pipeline_version: (f as any).pipeline_version || '2.3.0',
                                registry_version: (f as any).registry_version || '2.3.0',
                              };

                              navigator.clipboard.writeText(JSON.stringify(jsonOutput, null, 2));
                              setSavedToast('JSON Copied!');
                              setTimeout(() => setSavedToast(''), 3000);
                            };

                            const sensitiveFindings = (f as any).sensitive_findings || [];
                            const detectorsRunCount = 11;
                            const findingsCount = sensitiveFindings.length;

                            // Separate details by region group
                            const pageMatches = (item: FieldItem) => pageFilter === 'all' || (item.page || 1) === pageFilter;
                            const fieldsGroup = draftFields.map((item, idx) => ({ item, idx })).filter(({ item }) => (!item.structure_group || item.structure_group === 'fields') && pageMatches(item));
                            const listsGroup = draftFields.map((item, idx) => ({ item, idx })).filter(({ item }) => item.structure_group === 'lists');
                            const checkboxesGroup = draftFields.map((item, idx) => ({ item, idx })).filter(({ item }) => item.structure_group === 'checkboxes');
                            const signaturesGroup = draftFields.map((item, idx) => ({ item, idx })).filter(({ item }) => item.structure_group === 'signatures_and_stamps');
                            const imagesGroup = draftFields.map((item, idx) => ({ item, idx })).filter(({ item }) => item.structure_group === 'images_and_charts');
                            const codesGroup = draftFields.map((item, idx) => ({ item, idx })).filter(({ item }) => item.structure_group === 'codes');
                            const tableTotalsGroup = draftFields.map((item, idx) => ({ item, idx })).filter(({ item }) => item.structure_group === 'tables');

                            // Separate key details (at most 8) and more details inside fieldsGroup
                            const keyDetailsWithIdx = fieldsGroup.filter(({ item }) => !item.in_more_details || item.is_promoted);
                            const moreDetailsWithIdx = fieldsGroup.filter(({ item }) => item.in_more_details && !item.is_promoted);

                            return (
                              <div>
                                {(f.page_count || 1) > 1 && (
                                  <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap', marginBottom: '10px' }}>
                                    <span style={{ fontSize: '12px', color: 'var(--muted)' }}>Filter by page:</span>
                                    <select
                                      value={pageFilter}
                                      onChange={(e) => setPageFilter(e.target.value === 'all' ? 'all' : Number(e.target.value))}
                                      style={{ padding: '4px 8px', fontSize: '12px', borderRadius: '6px', border: '1px solid var(--line)', background: 'var(--bg)', color: 'var(--fg)' }}
                                    >
                                      <option value="all">All pages ({f.page_count})</option>
                                      {Array.from({ length: f.page_count || 1 }, (_, idx) => idx + 1).map((pNum) => (
                                        <option key={pNum} value={pNum}>Page {pNum}</option>
                                      ))}
                                    </select>
                                  </div>
                                )}

                                {/* Tables Section: Render table only if document really has one */}
                                {(() => {
                                  if (!draftTables || draftTables.length === 0) return null;

                                  const validTables = draftTables.filter((tbl) =>
                                    tbl &&
                                    tbl.headers &&
                                    tbl.headers.length > 0 &&
                                    tbl.rows &&
                                    tbl.rows.some((row) =>
                                      Object.values(row).some((v) => v && String(v).trim().length > 0)
                                    )
                                  );

                                  if (validTables.length === 0) return null;

                                  return (
                                    <div style={{ marginBottom: '20px' }}>
                                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
                                        <h3 style={{ margin: 0, fontSize: '15px' }}>Structured Tables ({validTables.length})</h3>
                                      </div>
                                      {validTables.map((tbl, tIdx) => {
                                        const isSummaryRow = (row: Record<string, string>) => {
                                          const text = Object.values(row).join(' ').toLowerCase();
                                          return /subtotal|sub-total|total tax|tax\b|vat\b|sales tax|grand total|^total\b|balance due|amount due/i.test(text);
                                        };
                                        const lineItems = tbl.rows.filter((r) => !isSummaryRow(r) && Object.values(r).some((v) => v && String(v).trim().length > 0));
                                        const tableSummaryRows = tbl.rows.filter((r) => isSummaryRow(r));

                                        // Extract summary totals: Subtotal, Tax, Total
                                        const summaryTotals: Array<{ label: string; value: string }> = [];
                                        tableSummaryRows.forEach((row) => {
                                          const keys = Object.keys(row);
                                          const labelKey = keys.find((k) => /desc|item|particular|name|type|label/i.test(k)) || keys[0];
                                          const valKey = keys.find((k) => /amount|total|price|val/i.test(k)) || keys[keys.length - 1];
                                          if (row[labelKey] || row[valKey]) {
                                            summaryTotals.push({ label: row[labelKey] || 'Total', value: row[valKey] || '' });
                                          }
                                        });
                                        tableTotalsGroup.forEach(({ item }) => {
                                          if (!summaryTotals.some((st) => st.label.toLowerCase() === item.label.toLowerCase())) {
                                            summaryTotals.push({ label: item.label || 'Total', value: item.value || '' });
                                          }
                                        });

                                        // Count unsure cells
                                        let unsureCellCount = 0;
                                        lineItems.forEach((row) => {
                                          tbl.headers.forEach((h) => {
                                            const val = row[h];
                                            if (!val || !val.trim() || val === '?' || val === '[unclear]') {
                                              unsureCellCount++;
                                            }
                                          });
                                        });

                                        return (
                                          <div key={tIdx} style={{ marginBottom: '20px', border: '1px solid var(--line)', borderRadius: '6px', padding: '14px', background: 'var(--panel)' }}>
                                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px', flexWrap: 'wrap', gap: '6px' }}>
                                              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                                                {/* Title: Table 1, page 1 - and row and column count */}
                                                <span style={{ fontWeight: 600, fontSize: '14px', color: 'var(--fg)' }}>
                                                  Table {tIdx + 1}, page {tbl.page || 1} ({lineItems.length} rows, {tbl.headers.length} columns)
                                                </span>
                                                {unsureCellCount > 0 && (
                                                  <span className="pill warn" style={{ fontSize: '11px', padding: '2px 6px' }}>
                                                    ⚠️ {unsureCellCount} unsure cell{unsureCellCount > 1 ? 's' : ''}
                                                  </span>
                                                )}
                                              </div>
                                              <div style={{ display: 'flex', gap: '6px' }}>
                                                <button type="button" className="btn" style={{ fontSize: '11px', padding: '2px 8px' }} onClick={() => addTableColumn(tIdx)}>+ Column</button>
                                                <button type="button" className="btn" style={{ fontSize: '11px', padding: '2px 8px' }} onClick={() => addTableRow(tIdx)}>+ Row</button>
                                              </div>
                                            </div>

                                            {/* Arithmetic check status badges */}
                                            {tbl.arithmetic_checks && tbl.arithmetic_checks.length > 0 && (
                                              <div style={{ marginBottom: '8px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
                                                {tbl.arithmetic_checks.map((chk, cIdx) => (
                                                  <div
                                                    key={cIdx}
                                                    style={{
                                                      fontSize: '11px',
                                                      padding: '3px 6px',
                                                      borderRadius: '4px',
                                                      background: chk.status === 'verified' ? '#f0fdf4' : '#fef2f2',
                                                      color: chk.status === 'verified' ? '#166534' : '#991b1b',
                                                      border: `1px solid ${chk.status === 'verified' ? '#bbf7d0' : '#fecaca'}`,
                                                    }}
                                                  >
                                                    <span>{chk.status === 'verified' ? '✓ ' : '⚠️ '}</span>
                                                    <span><strong>{chk.type.toUpperCase()}:</strong> {chk.message}</span>
                                                  </div>
                                                ))}
                                              </div>
                                            )}

                                            {/* If cell filling failed, show notice with words found instead of an empty grid */}
                                            {(tbl as any).filling_status === 'failed' && (
                                              <div style={{ padding: '10px 14px', background: 'rgba(239, 68, 68, 0.08)', border: '1px solid #fca5a5', color: '#b91c1c', borderRadius: '6px', marginBottom: '10px', fontSize: '13px' }}>
                                                ⚠️ {(tbl as any).message || 'Table could not be filled from detected regions.'}
                                              </div>
                                            )}

                                            {/* Part 2: Wide tables scroll sideways inside their own box with the first column kept in view. Long tables scroll inside box with header kept in view. All rows shown. */}
                                            <div className="table-grid-wrapper">
                                              <table className="table-grid">
                                                <thead>
                                                  <tr>
                                                    <th style={{ width: '40px', textAlign: 'center' }}>#</th>
                                                    {tbl.headers.map((h, hIdx) => {
                                                      const isNumericHeader = /amount|total|price|qty|quantity|rate|balance|due|subtotal|tax|vat/i.test(h);
                                                      return (
                                                        <th key={hIdx} style={{ textAlign: isNumericHeader ? 'right' : 'left', verticalAlign: 'top', minWidth: isNumericHeader ? '95px' : '150px' }}>
                                                          <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: isNumericHeader ? 'flex-end' : 'flex-start', gap: '4px' }}>
                                                            <textarea
                                                              className="table-header-textarea"
                                                              rows={Math.max(1, Math.ceil(h.length / 14))}
                                                              value={h}
                                                              onChange={(e) => updateTableHeader(tIdx, hIdx, e.target.value)}
                                                              style={{ textAlign: isNumericHeader ? 'right' : 'left' }}
                                                              aria-label={`Header for column ${hIdx + 1}`}
                                                            />
                                                            <button
                                                              type="button"
                                                              onClick={() => removeTableColumn(tIdx, hIdx)}
                                                              title="Delete column"
                                                              style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--muted)', fontSize: '11px', marginTop: '2px' }}
                                                            >
                                                              ✕
                                                            </button>
                                                          </div>
                                                        </th>
                                                      );
                                                    })}
                                                    <th style={{ width: '32px', textAlign: 'center' }}></th>
                                                  </tr>
                                                </thead>
                                                <tbody>
                                                  {lineItems.map((row, rIdx) => (
                                                    <tr key={rIdx}>
                                                      <td style={{ textAlign: 'center', color: 'var(--muted)', fontSize: '11px', fontWeight: 500, verticalAlign: 'top', paddingTop: '8px' }}>{rIdx + 1}</td>
                                                      {tbl.headers.map((h, hIdx) => {
                                                        const cellVal = row[h] || '';
                                                        const isCellUnsure = cellVal === '?' || cellVal === '[unclear]';
                                                        const isNumericCol = /amount|total|price|qty|quantity|rate|balance|due|subtotal|tax|vat/i.test(h) || /^[\$€£]?\s*-?\d+([,\.]\d+)?%?$/.test(cellVal.trim());
                                                        return (
                                                          <td key={hIdx} style={{ verticalAlign: 'top', minWidth: isNumericCol ? '95px' : '150px' }}>
                                                            <textarea
                                                              rows={1}
                                                              className={`table-cell-input ${isNumericCol ? 'table-cell-number' : ''}`}
                                                              value={cellVal}
                                                              onChange={(e) => {
                                                                e.target.style.height = 'auto';
                                                                e.target.style.height = `${e.target.scrollHeight}px`;
                                                                updateTableCell(tIdx, rIdx, h, e.target.value);
                                                              }}
                                                              placeholder=""
                                                              style={{
                                                                border: isCellUnsure ? '1px solid #f59e0b' : undefined,
                                                                background: isCellUnsure ? 'rgba(245, 158, 11, 0.08)' : undefined,
                                                              }}
                                                              aria-label={`Row ${rIdx + 1} ${h}`}
                                                            />
                                                          </td>
                                                        );
                                                      })}
                                                      <td style={{ textAlign: 'center', verticalAlign: 'top', paddingTop: '6px' }}>
                                                        <button
                                                          type="button"
                                                          onClick={() => removeTableRow(tIdx, rIdx)}
                                                          title="Delete row"
                                                          style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#ef4444', fontSize: '12px' }}
                                                        >
                                                          ✕
                                                        </button>
                                                      </td>
                                                    </tr>
                                                  ))}
                                                </tbody>
                                              </table>
                                            </div>

                                            {/* Summary block under table: Subtotal, Tax, Total shown once */}
                                            {summaryTotals.length > 0 && (
                                              <div style={{ marginTop: '14px', display: 'flex', justifyContent: 'flex-end' }}>
                                                <div style={{ minWidth: '240px', maxWidth: '320px', padding: '10px 14px', background: 'rgba(255, 255, 255, 0.03)', border: '1px solid var(--border)', borderRadius: '6px' }}>
                                                  <div style={{ fontSize: '11px', fontWeight: 600, color: 'var(--muted)', textTransform: 'uppercase', marginBottom: '6px' }}>Summary Totals</div>
                                                  {summaryTotals.map((tot, sIdx) => (
                                                    <div key={sIdx} style={{ display: 'flex', justifyContent: 'space-between', padding: '4px 0', fontSize: '13px', borderTop: sIdx > 0 ? '1px dashed var(--border)' : 'none' }}>
                                                      <span style={{ color: 'var(--muted)', fontWeight: 500 }}>{tot.label}:</span>
                                                      <span style={{ fontWeight: 600, fontFamily: 'monospace' }}>{tot.value}</span>
                                                    </div>
                                                  ))}
                                                </div>
                                              </div>
                                            )}
                                          </div>
                                        );
                                      })}
                                    </div>
                                  );
                                })()}

                                <datalist id="doc-label-suggestions">
                                  {labelSuggestions.map((sug, sIdx) => (
                                    <option key={sIdx} value={sug} />
                                  ))}
                                </datalist>

                                {draftFields.length === 0 && (
                                  <p className="sub">No details extracted.</p>
                                )}

                                {detailsViewMode === 'table' ? (
                                  <div style={{ overflowX: 'auto', border: '1px solid var(--border)', borderRadius: '6px', marginBottom: '16px' }}>
                                    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px' }}>
                                      <thead>
                                        <tr style={{ background: 'var(--card-hover)', borderBottom: '1px solid var(--border)' }}>
                                          <th style={{ width: '35%', padding: '6px 10px', textAlign: 'left', fontWeight: 600 }}>Label</th>
                                          <th style={{ width: '65%', padding: '6px 10px', textAlign: 'left', fontWeight: 600 }}>Value</th>
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {draftFields.map((fld, idx) => {
                                          const dispVal = fld.value;
                                          return (
                                            <tr
                                              key={idx}
                                              style={{
                                                borderBottom: '1px solid var(--border)',
                                                background: activeDetailIdx === idx ? 'rgba(2, 132, 199, 0.08)' : 'transparent',
                                                cursor: 'pointer',
                                              }}
                                              onClick={() => handleDetailClick(idx, fld.bbox)}
                                            >
                                              <td style={{ padding: '6px 10px', fontWeight: 500, color: 'var(--muted)', verticalAlign: 'top' }}>
                                                {fld.label || <span style={{ color: '#f59e0b', fontStyle: 'italic' }}>needs label</span>}
                                              </td>
                                              <td style={{ padding: '6px 10px', verticalAlign: 'top' }}>
                                                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
                                                  <span>{dispVal}</span>
                                                </div>
                                              </td>
                                            </tr>
                                          );
                                        })}
                                      </tbody>
                                    </table>
                                  </div>
                                ) : (
                                  <div>
                                    {draftFields.map((item, idx) =>
                                      renderFieldRow(item, idx, false)
                                    )}
                                  </div>
                                )}
                              </div>
                            );
                          })()}

                          <div className="toolbar" style={{ marginTop: '16px', display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                            <button id="add" type="button" onClick={addDetailRow}>
                              Add another field
                            </button>
                            <button
                              type="button"
                              className="btn"
                              onClick={() => handleAcceptAllSuggestions(f.id)}
                              title="Accept all generated suggestions into verified"
                            >
                              ✓ Accept all suggestions
                            </button>
                            <button
                              id="sv"
                              type="button"
                              className="pri"
                              onClick={saveChanges}
                            >
                              Save changes
                            </button>
                            <button
                              type="button"
                              className="btn"
                              onClick={() => handleBulkVerifyClean(batch.id)}
                              title="Bulk verify all clean documents in this batch"
                            >
                              ✓ Bulk verify clean documents
                            </button>
                            <button
                              type="button"
                              className="btn"
                              onClick={() => {
                                window.open(api.getCorrectionsExportUrl('csv'), '_blank');
                              }}
                              title="Export all user-reviewed corrections as CSV"
                            >
                              📥 Corrections (CSV)
                            </button>
                            <button
                              type="button"
                              className="btn"
                              onClick={() => {
                                window.open(api.getCorrectionsExportUrl('json'), '_blank');
                              }}
                              title="Export all user-reviewed corrections as JSON"
                            >
                              📥 Corrections (JSON)
                            </button>
                            {savedToast && (
                              <span className="toast">{savedToast}</span>
                            )}
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              );
            })()}
          </div>
        )}
      </main>
    </div>
  );
}
