import React, { useEffect, useMemo, useRef, useState } from 'react';
import { api, API_BASE, pingBackendWithColdStartRetry, BatchCategoriesResponse, BatchItem, BatchPersonalDetailsResponse, FieldItem, FileItem, TableItem, User } from './api/client';
import {
  ALL_TOUR_STEPS,
  GuidedTourOverlay,
  OneTimeTipBanner,
  PrivacyChoiceModal,
  SettingsModal,
  TipKey,
} from './components/OnboardingAndPrivacy';
import {
  bindBatchFilesToLocalFiles,
  clearLocalPreviewCaches,
  getCachedPdfPreviewUrl,
  getLocalFile,
  getOrCreateImagePreview,
  isImageFile,
  isPdfFile,
  prefetchLocalPreview,
  registerLocalFilesForBatch,
  renderPdfPageToUrl,
} from './utils/localPreview';

type ViewMode = 'auth' | 'dash' | 'proc' | 'results' | 'view' | 'past';

function formatIST(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return (
      new Date(iso).toLocaleString('en-IN', {
        timeZone: 'Asia/Kolkata',
        day: '2-digit',
        month: '2-digit',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: true,
      }) + ' IST'
    );
  } catch {
    return iso;
  }
}

function formatISTTimeOnly(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return (
      new Date(iso).toLocaleTimeString('en-IN', {
        timeZone: 'Asia/Kolkata',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: true,
      }) + ' IST'
    );
  } catch {
    return iso;
  }
}

function formatDuration(sec?: number | null): string {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return '—';
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}m ${s}s`;
}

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

const serverPreviewCache = new Map<string, string>();

async function fetchAndCacheServerPreview(fileId: string, page: number, signal?: AbortSignal): Promise<string> {
  const key = `${fileId}:${page}`;
  const existing = serverPreviewCache.get(key);
  if (existing) return existing;
  const token = localStorage.getItem('token');
  let lastErr: Error = new Error('Preview unavailable');
  for (let attempt = 0; attempt < 3; attempt++) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    try {
      const resp = await fetch(`${API_BASE}/files/${fileId}/page/${page}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        signal,
      });
      if (!resp.ok) {
        const errData = await resp.json().catch(() => ({}));
        lastErr = new Error(errData.detail || `Preview unavailable (HTTP ${resp.status})`);
        if (resp.status >= 500 && attempt < 2) {
          await new Promise((r) => setTimeout(r, 400 * (attempt + 1)));
          continue;
        }
        throw lastErr;
      }
      const blob = await resp.blob();
      if (!blob || blob.size === 0) {
        throw new Error('Empty preview image returned');
      }
      const objUrl = URL.createObjectURL(blob);
      if (serverPreviewCache.size > 80) {
        const firstKey = serverPreviewCache.keys().next().value;
        if (firstKey) serverPreviewCache.delete(firstKey);
      }
      serverPreviewCache.set(key, objUrl);
      return objUrl;
    } catch (err: any) {
      if (signal?.aborted || err?.name === 'AbortError') throw err;
      lastErr = err instanceof Error ? err : new Error('Preview unavailable');
      if (attempt < 2) {
        await new Promise((r) => setTimeout(r, 400 * (attempt + 1)));
        continue;
      }
    }
  }
  throw lastErr;
}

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
  const [batchHistory, setBatchHistory] = useState<any[]>([]);
  const [deleteAllConfirmOpen, setDeleteAllConfirmOpen] = useState(false);
  const [deleteAllConfirmText, setDeleteAllConfirmText] = useState('');
  const [adminPanelOpen, setAdminPanelOpen] = useState(false);
  const [adminHealth, setAdminHealth] = useState<any>(null);
  const [adminRetentionMode, setAdminRetentionMode] = useState<'until_deleted' | 'days'>('until_deleted');
  const [adminRetentionDays, setAdminRetentionDays] = useState<string>('30');
  const [adminAllowExtend, setAdminAllowExtend] = useState<boolean>(true);
  const [adminBusy, setAdminBusy] = useState<boolean>(false);
  const [adminMsg, setAdminMsg] = useState<string>('');
  const [isUploading, setIsUploading] = useState(false);
  const [isDragOver, setIsDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [openingBatchId, setOpeningBatchId] = useState<string | null>(null);
  const [deletingBatchId, setDeletingBatchId] = useState<string | null>(null);
  const [sendBatchTarget, setSendBatchTarget] = useState<{ id: string; name: string; incompleteCount?: number } | null>(null);
  const [sendEmail, setSendEmail] = useState('');
  const [sendPassword, setSendPassword] = useState('');
  const [sendShowPassword, setSendShowPassword] = useState(false);
  const [sendBusy, setSendBusy] = useState(false);
  const [sendError, setSendError] = useState('');
  const [sendSuccess, setSendSuccess] = useState('');
  const [emailVerifyState, setEmailVerifyState] = useState<{
    checking: boolean;
    checkedEmail?: string;
    status?: string;
    message?: string;
    reason?: string;
    suggestion?: string | null;
    can_send?: boolean;
    requires_send_anyway?: boolean;
    provider?: string;
  } | null>(null);
  const [sendAnyway, setSendAnyway] = useState(false);
  const [sendRequireConfirm, setSendRequireConfirm] = useState(false);
  const [sendConfirmCodeSent, setSendConfirmCodeSent] = useState(false);
  const [sendConfirmCode, setSendConfirmCode] = useState('');
  const [sendConfirmBusy, setSendConfirmBusy] = useState(false);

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
  const [googleClientId, setGoogleClientId] = useState<string>(
    ((import.meta as any).env?.VITE_GOOGLE_CLIENT_ID || '').trim()
  );
  const [googleBlockedNote, setGoogleBlockedNote] = useState('');
  const googleBtnRef = useRef<HTMLDivElement | null>(null);
  const googleNonceRef = useRef<string>('');
  const [linkGoogleOpen, setLinkGoogleOpen] = useState(false);
  const [linkGooglePassword, setLinkGooglePassword] = useState('');
  const [linkGoogleError, setLinkGoogleError] = useState('');
  const [linkGoogleSuccess, setLinkGoogleSuccess] = useState('');
  const linkGoogleBtnRef = useRef<HTMLDivElement | null>(null);
  const linkGoogleNonceRef = useRef<string>('');
  const [isWakingUp, setIsWakingUp] = useState(false);
  const [wakingElapsed, setWakingElapsed] = useState(0);
  const [isExportingAccount, setIsExportingAccount] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [privacyBusy, setPrivacyBusy] = useState(false);
  const [tourActive, setTourActive] = useState(false);
  const [tourStepIdx, setTourStepIdx] = useState(0);
  const [tipsVersion, setTipsVersion] = useState(0);

  const visibleTourSteps = useMemo(() => {
    const canLinkGoogle = Boolean(
      user && user.auth_provider === 'password' && !user.google_linked && googleClientId
    );
    return ALL_TOUR_STEPS.filter((s) => (s.id === 'link-google' ? canLinkGoogle : true));
  }, [user, googleClientId]);

  const needsPrivacyChoice = Boolean(user && (user.allow_external_ai === null || user.allow_external_ai === undefined));

  const isTourSeenForUser = (u: User | null): boolean => {
    if (!u) return true;
    const st = u.tour_state;
    if (st && st.version === 1 && (st.status === 'completed' || st.status === 'skipped')) {
      return true;
    }
    return Boolean(localStorage.getItem(`ecm_tour_done_${u.id}`));
  };

  useEffect(() => {
    if (!user || needsPrivacyChoice || view !== 'dash' || isUploading) return;
    if (!isTourSeenForUser(user)) {
      setTourStepIdx(0);
      setTourActive(true);
    }
  }, [user, needsPrivacyChoice, view, isUploading]);

  useEffect(() => {
    if (isUploading && tourActive) {
      setTourActive(false);
    }
  }, [isUploading, tourActive]);

  useEffect(() => {
    if (!user) return;
    const onStorage = (e: StorageEvent) => {
      if (e.key === `ecm_tour_done_${user.id}` && e.newValue) {
        setTourActive(false);
      }
      if (e.key === `ecm_tips_seen_${user.id}`) {
        setTipsVersion((v) => v + 1);
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [user]);

  const completeTour = (status: 'completed' | 'skipped') => {
    setTourActive(false);
    if (!user) return;
    localStorage.setItem(`ecm_tour_done_${user.id}`, status);
    const nextState = {
      tour_name: 'welcome_tour',
      version: 1,
      status,
      updated_at: new Date().toISOString(),
    };
    setUser((prev) => (prev ? { ...prev, tour_state: nextState } : prev));
    api.updateOnboarding({ tour_status: status, tour_version: 1 }).catch(() => {
      // keep local fallback if server is temporarily unreachable
    });
  };

  const handleSavePrivacy = async (allowExternalAi: boolean) => {
    if (!user) return;
    setPrivacyBusy(true);
    try {
      await api.updatePrivacyPreference(allowExternalAi);
      setUser({ ...user, allow_external_ai: allowExternalAi });
    } catch {
      // keep modal open on failure
    } finally {
      setPrivacyBusy(false);
    }
  };

  const getSeenTips = (): Record<string, boolean> => {
    if (!user) return {};
    const serverTips = user.tips_seen || {};
    try {
      const localTips = JSON.parse(localStorage.getItem(`ecm_tips_seen_${user.id}`) || '{}');
      return { ...localTips, ...serverTips };
    } catch {
      return { ...serverTips };
    }
  };

  const dismissTip = (tipKey: TipKey) => {
    if (!user) return;
    const seen = getSeenTips();
    seen[tipKey] = true;
    localStorage.setItem(`ecm_tips_seen_${user.id}`, JSON.stringify(seen));
    setUser((prev) => (prev ? { ...prev, tips_seen: { ...(prev.tips_seen || {}), [tipKey]: true } } : prev));
    setTipsVersion((v) => v + 1);
    api.updateOnboarding({ tip_key: tipKey }).catch(() => {
      // keep local fallback if server is temporarily unreachable
    });
  };

  const duplicateFileNames = useMemo(() => {
    const counts = new Map<string, number>();
    for (const item of batch?.files || []) {
      counts.set(item.name, (counts.get(item.name) || 0) + 1);
    }
    return new Set([...counts.entries()].filter(([, cnt]) => cnt > 1).map(([nm]) => nm));
  }, [batch?.files]);

  const formatFileDisplayName = (file: { name: string; relative_path?: string }) => {
    if (
      duplicateFileNames.has(file.name) &&
      file.relative_path &&
      file.relative_path !== file.name
    ) {
      return file.relative_path;
    }
    return file.name;
  };

  // Batch Personal Information Modal
  const [showPersonalModal, setShowPersonalModal] = useState(false);

  const activeTipKey: TipKey | null = useMemo(() => {
    if (!user || needsPrivacyChoice || tourActive) return null;
    const seen = getSeenTips();
    let candidate: TipKey | null = null;
    if (sendBatchTarget) candidate = 'send';
    else if (showPersonalModal) candidate = 'personal';
    else if (view === 'proc') candidate = 'reading';
    else if (view === 'results') candidate = 'results';
    else if (view === 'view') candidate = 'check';
    else if (view === 'past') candidate = 'past';
    if (candidate && !seen[candidate]) return candidate;
    return null;
  }, [user, needsPrivacyChoice, tourActive, sendBatchTarget, showPersonalModal, view, tipsVersion]);
  const [personalLoading, setPersonalLoading] = useState(false);
  const [personalError, setPersonalError] = useState('');
  const [personalData, setPersonalData] = useState<BatchPersonalDetailsResponse | null>(null);
  const [revealedPersonalKeys, setRevealedPersonalKeys] = useState<Record<string, boolean>>({});
  const [revealAllPersonal, setRevealAllPersonal] = useState(false);
  const [addingForFileId, setAddingForFileId] = useState<string | null>(null);
  const [addLabel, setAddLabel] = useState('');
  const [addValue, setAddValue] = useState('');
  const [editingOverride, setEditingOverride] = useState<{ fileId: string; overrideId: string; label: string; value: string } | null>(null);
  const [personalActionBusy, setPersonalActionBusy] = useState(false);
  const [showMoreMenu, setShowMoreMenu] = useState(false);
  const [collapsedPersonalGroups, setCollapsedPersonalGroups] = useState<Record<string, boolean>>({});
  const [personalViewMode, setPersonalViewMode] = useState<'files' | 'individuals'>('files');
  const [showCategoriesPanel, setShowCategoriesPanel] = useState(false);
  const [categoriesLoading, setCategoriesLoading] = useState(false);
  const [categoriesData, setCategoriesData] = useState<BatchCategoriesResponse | null>(null);
  const [selectedCategoryId, setSelectedCategoryId] = useState<string | null>(null);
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

    setPreviewError('');
    const cachedImmediate =
      serverPreviewCache.get(`${activeFileId}:${previewPage}`) ||
      getCachedPdfPreviewUrl(activeFileId, previewPage);
    if (cachedImmediate) {
      setPreviewObjectUrl(cachedImmediate);
      setPreviewLoading(false);
    } else {
      setPreviewLoading(true);
    }

    const run = async () => {
      try {
        const timeoutPromise = new Promise<never>((_, reject) => {
          timeoutId = setTimeout(() => reject(new Error('Preview timed out after 20s')), 20000);
        });

        const localFile = getLocalFile(activeFileId, activeFile.name, batch?.id);
        console.timeEnd(`preview:blob-ready:${tag}`);

        const renderPromise = (async () => {
          let renderedLocally = false;
          if (localFile && isImageFile(localFile) && (activeFile.page_count || 1) <= 1) {
            try {
              const { fullUrl, thumbUrl } = await getOrCreateImagePreview(activeFileId, localFile);
              if (controller.signal.aborted) return;
              if (thumbUrl) {
                setPreviewObjectUrl(thumbUrl);
                setPreviewLoading(false);
              }
              setPreviewObjectUrl(fullUrl);
              renderedLocally = true;
              console.timeEnd(`preview:decoded-or-rendered:${tag}`);
            } catch {
              // Fall back to server-rendered preview if local browser image decode fails
            }
          } else if (localFile && isPdfFile(localFile)) {
            try {
              const pdfPromise = renderPdfPageToUrl(
                activeFileId,
                localFile,
                previewPage,
                (task) => {
                  activeRenderTask = task;
                },
                controller.signal
              );
              const serverFallbackPromise = fetchAndCacheServerPreview(
                activeFileId,
                previewPage,
                controller.signal
              );
              const winnerUrl = await Promise.any([pdfPromise, serverFallbackPromise]);
              if (controller.signal.aborted) return;
              setPreviewObjectUrl(winnerUrl);
              renderedLocally = true;
              console.timeEnd(`preview:decoded-or-rendered:${tag}`);
            } catch (localErr: any) {
              if (controller.signal.aborted || localErr?.name === 'AbortError' || localErr?.name === 'RenderingCancelledException') {
                throw localErr;
              }
            }
          }
          if (!renderedLocally) {
            const objUrl = await fetchAndCacheServerPreview(activeFileId, previewPage, controller.signal);
            if (controller.signal.aborted) return;
            setPreviewObjectUrl(objUrl);
            console.timeEnd(`preview:decoded-or-rendered:${tag}`);
          }
        })();

        await Promise.race([renderPromise, timeoutPromise]);
        if (!controller.signal.aborted) {
          setPreviewLoading(false);
          console.timeEnd(`preview:file-selected:${tag}`);
          console.timeEnd(`preview:shown:${tag}`);

          // Prefetch next preview in background without starving active render
          if (batch) {
            const nextFile = batch.files[activeFileIndex + 1];
            if (nextFile) {
              setTimeout(() => {
                const nLocal = getLocalFile(nextFile.id, nextFile.name, batch.id);
                if (nLocal) {
                  prefetchLocalPreview(nextFile.id, nLocal);
                } else {
                  fetchAndCacheServerPreview(nextFile.id, 1).catch(() => {});
                }
              }, 120);
            }
          }
        }
      } catch (err: any) {
        if (controller.signal.aborted || err?.name === 'AbortError' || err?.name === 'RenderingCancelledException') {
          return;
        }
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
    setRevealAllPersonal(false);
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
          if (h.google_client_id && !googleClientId) {
            setGoogleClientId(String(h.google_client_id).trim());
          }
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
      const [list, hist] = await Promise.all([
        api.listBatches(),
        api.getBatchHistory().catch(() => []),
      ]);
      setPastBatches(list);
      setBatchHistory(Array.isArray(hist) ? hist : []);
    } catch {
      // Ignored
    }
  };

  // Polling during processing
  useEffect(() => {
    if (view !== 'proc' || !currentBatchId) return;

    let isMounted = true;
    let consecutiveFailures = 0;
    const interval = setInterval(async () => {
      try {
        const b = await api.getBatch(currentBatchId);
        consecutiveFailures = 0;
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
        if (err?.status === 401 || err?.message?.includes('401')) {
          clearInterval(interval);
          setView('auth');
          return;
        }
        if (err?.status === 404 || err?.message?.includes('404')) {
          clearInterval(interval);
          setBatch(null);
          setCurrentBatchId(null);
          setView('dash');
          return;
        }
        consecutiveFailures += 1;
        if (consecutiveFailures >= 5) {
          clearInterval(interval);
        }
      }
    }, 1000);

    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, [view, currentBatchId]);

  useEffect(() => {
    if (view !== 'auth' || authMode !== 'in' || !googleClientId) return;
    if (typeof window !== 'undefined' && window.location.hostname.endsWith('.trycloudflare.com')) {
      setGoogleBlockedNote('Google Sign-In is unavailable on temporary Cloudflare Tunnel links. Use Email & Password or Register.');
      return;
    }
    let cancelled = false;
    const arr = new Uint8Array(16);
    window.crypto.getRandomValues(arr);
    const nonce = Array.from(arr, (b) => b.toString(16).padStart(2, '0')).join('');
    googleNonceRef.current = nonce;

    const initGis = () => {
      if (cancelled) return;
      const gis = (window as any).google?.accounts?.id;
      if (!gis || !googleBtnRef.current) return false;
      setGoogleBlockedNote('');
      gis.initialize({
        client_id: googleClientId,
        nonce,
        auto_select: false,
        callback: async (resp: any) => {
          if (!resp?.credential) {
            setAuthError('Google sign-in was cancelled.');
            return;
          }
          setAuthError('');
          try {
            const data = await api.googleLogin(resp.credential, googleNonceRef.current);
            setUser(data.user);
            setView('dash');
            loadPastBatches();
          } catch (err: any) {
            setAuthError(err?.message || 'Google sign-in failed.');
          }
        },
      });
      googleBtnRef.current.innerHTML = '';
      gis.renderButton(googleBtnRef.current, {
        theme: 'filled_black',
        size: 'large',
        text: 'continue_with',
        width: 320,
      });
      return true;
    };

    if (!initGis()) {
      const timer = window.setInterval(() => {
        if (initGis()) window.clearInterval(timer);
      }, 300);
      const failTimer = window.setTimeout(() => {
        window.clearInterval(timer);
        if (!cancelled && !(window as any).google?.accounts?.id) {
          setGoogleBlockedNote('Google Sign-In script was blocked by your browser or network.');
        }
      }, 4500);
      return () => {
        cancelled = true;
        window.clearInterval(timer);
        window.clearTimeout(failTimer);
      };
    }
    return () => {
      cancelled = true;
    };
  }, [view, authMode, googleClientId]);

  useEffect(() => {
    if (!linkGoogleOpen || !googleClientId) return;
    const arr = new Uint8Array(16);
    window.crypto.getRandomValues(arr);
    const nonce = Array.from(arr, (b) => b.toString(16).padStart(2, '0')).join('');
    linkGoogleNonceRef.current = nonce;
    const gis = (window as any).google?.accounts?.id;
    if (!gis || !linkGoogleBtnRef.current) return;
    gis.initialize({
      client_id: googleClientId,
      nonce,
      auto_select: false,
      callback: async (resp: any) => {
        if (!resp?.credential) return;
        if (!linkGooglePassword) {
          setLinkGoogleError('Enter your current password first before clicking Continue with Google.');
          return;
        }
        setLinkGoogleError('');
        setLinkGoogleSuccess('');
        try {
          const out = await api.linkGoogleAccount(linkGooglePassword, resp.credential, linkGoogleNonceRef.current);
          setLinkGoogleSuccess(`Linked Google account: ${out.linked_email}`);
          setLinkGooglePassword('');
          setUser((u: any) => (u ? { ...u, google_linked: true } : u));
        } catch (err: any) {
          setLinkGoogleError(err?.message || 'Failed to link Google account.');
        }
      },
    });
    linkGoogleBtnRef.current.innerHTML = '';
    gis.renderButton(linkGoogleBtnRef.current, {
      theme: 'filled_black',
      size: 'medium',
      text: 'continue_with',
      width: 280,
    });
  }, [linkGoogleOpen, googleClientId, linkGooglePassword]);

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
    try {
      (window as any).google?.accounts?.id?.disableAutoSelect?.();
    } catch {
      // ignore
    }
    await api.logout();
    setUser(null);
    clearLocalPreviewCaches();
    setBatch(null);
    setCurrentBatchId(null);
    setDraftFields([]);
    setDraftTables([]);
    setView('auth');
  };

  // Supported File Extensions: Synced with backend SUPPORTED_EXTENSIONS (28 types).
  const SUPPORTED_EXTS = [
    '.pdf', '.jpg', '.jpeg', '.png', '.tif', '.tiff', '.heic', '.webp', '.bmp',
    '.docx', '.doc', '.rtf', '.odt',
    '.xlsx', '.xls', '.csv', '.tsv', '.ods',
    '.txt', '.md', '.eml', '.msg',
    '.pptx', '.ppt', '.html', '.xml', '.json', '.zip',
  ];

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

  const MAX_BATCH_MB = 500;
  const MAX_BATCH_BYTES = MAX_BATCH_MB * 1024 * 1024;
  const totalStagedBytes = stagedFiles.reduce((acc, s) => acc + (s.file?.size || 0), 0);
  const remainingBatchBytes = Math.max(0, MAX_BATCH_BYTES - totalStagedBytes);
  const exceedsBatchLimit = totalStagedBytes > MAX_BATCH_BYTES;

  const handleStartReading = async () => {
    if (stagedFiles.length === 0) return;
    if (exceedsBatchLimit) {
      alert(`Combined batch size (${(totalStagedBytes / (1024 * 1024)).toFixed(1)} MB) exceeds the ${MAX_BATCH_MB} MB limit. Remove some files to continue.`);
      return;
    }
    setIsUploading(true);
    setUploadProgress({ current: 0, total: stagedFiles.length });

    try {
      const batchName = `Batch · ${stagedFiles.length} files`;
      const batchRes = await api.initBatch(batchName);
      const batchId = batchRes.id;
      setCurrentBatchId(batchId);
      registerLocalFilesForBatch(batchId, stagedFiles.map((s) => s.file));

      // Upload in chunks of 10; backend starts processing each chunk immediately upon arrival
      const CHUNK_SIZE = 10;
      let uploadedCount = 0;

      for (let i = 0; i < stagedFiles.length; i += CHUNK_SIZE) {
        const chunk = stagedFiles.slice(i, i + CHUNK_SIZE);
        const chunkFiles = chunk.map((c) => c.file);
        const chunkPaths = chunk.map((c) => c.relativePath);

        await api.appendBatchFiles(batchId, chunkFiles, chunkPaths);
        uploadedCount += chunk.length;
        setUploadProgress({ current: uploadedCount, total: stagedFiles.length });
        if (i === 0) {
          const partialBatch = await api.getBatch(batchId);
          bindBatchFilesToLocalFiles(batchId, partialBatch.files);
          setBatch(partialBatch);
          setView('proc');
        }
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

  // Auto-refresh Past uploads while any batch is still running
  useEffect(() => {
    if (view !== 'past' || !user) return;
    const hasRunning = pastBatches.some((pb) => !pb.completed_at && ((pb.done_count ?? 0) + (pb.failed_count ?? 0) < (pb.file_count ?? 0)));
    if (!hasRunning) return;
    let failures = 0;
    const id = setInterval(() => {
      api.listBatches()
        .then((list) => {
          failures = 0;
          setPastBatches(list);
        })
        .catch(() => {
          failures += 1;
          if (failures >= 3) clearInterval(id);
        });
    }, 5000);
    return () => clearInterval(id);
  }, [view, user, pastBatches]);

  // Open an existing batch from history
  const openBatch = async (batchId: string) => {
    setOpeningBatchId(batchId);
    try {
      const b = await api.getBatch(batchId);
      setBatch(b);
      setCurrentBatchId(b.id);
      const allFinished =
        b.files.length > 0 &&
        b.files.every((f) => f.stage === 'Done' || f.stage === 'Failed');
      setView(allFinished ? 'results' : 'proc');
      // Prefetch first 4 server previews in background so clicking any file displays instantly
      setTimeout(() => {
        for (const pf of b.files.slice(0, 4)) {
          if (!getLocalFile(pf.id, pf.name, b.id)) {
            fetchAndCacheServerPreview(pf.id, 1).catch(() => {});
          }
        }
      }, 50);
    } catch (err: any) {
      alert(`Could not open batch: ${err.message}`);
    } finally {
      setOpeningBatchId(null);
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
      // Handled silently; UI keeps prior document type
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
    const targetId = currentBatchId || batch?.id;
    if (targetId) {
      try {
        await api.deleteBatch(targetId);
        setPastBatches((prev) => prev.filter((x) => x.id !== targetId));
      } catch (err: any) {
        alert(err?.message || 'Could not clear this batch');
        return;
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
  const stepNames: Record<Exclude<ViewMode, 'past'>, string> = {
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
        {user && (user as any).role === 'admin' && (
          <button
            type="button"
            className="sec"
            style={{ fontSize: '12px', padding: '4px 10px' }}
            onClick={async () => {
              setAdminPanelOpen(true);
              setAdminMsg('');
              setAdminBusy(true);
              try {
                const [pol, hlth] = await Promise.all([
                  api.getRetentionPolicy(),
                  api.getAdminSystemHealth(),
                ]);
                setAdminRetentionMode(pol.mode === 'days' ? 'days' : 'until_deleted');
                if (pol.retention_days) setAdminRetentionDays(String(pol.retention_days));
                setAdminAllowExtend(Boolean(pol.allow_user_extend));
                setAdminHealth(hlth);
              } catch (err: any) {
                setAdminMsg(err?.message || 'Failed to load admin settings');
              } finally {
                setAdminBusy(false);
              }
            }}
          >
            Admin: Retention & Health
          </button>
        )}
        {user && (user as any).auth_provider === 'password' && !(user as any).google_linked && googleClientId && (
          <button
            id="tour-link-google"
            type="button"
            className="sec"
            style={{ fontSize: '12px', padding: '4px 10px' }}
            onClick={() => {
              setLinkGoogleOpen(true);
              setLinkGooglePassword('');
              setLinkGoogleError('');
              setLinkGoogleSuccess('');
            }}
          >
            Link Google
          </button>
        )}
        {user && (
          <>
            <button
              type="button"
              className="sec"
              style={{ fontSize: '12px', padding: '4px 10px' }}
              onClick={() => {
                setView('dash');
                setTourStepIdx(0);
                setTourActive(true);
              }}
            >
              Tour
            </button>
            <button
              type="button"
              className="sec"
              style={{ fontSize: '12px', padding: '4px 10px' }}
              onClick={() => setSettingsOpen(true)}
            >
              Settings
            </button>
          </>
        )}
        {user && (
          <button id="out" onClick={handleLogout}>
            Sign out
          </button>
        )}
      </header>

      {/* Step indicator matching demo */}
      <ol id="tour-step-tabs" className="steps">
        {(Object.keys(stepNames) as Array<Exclude<ViewMode, 'past'>>).map((k) => {
          const canJump =
            (k === 'dash' && !!user) ||
            (k === 'results' && !!batch) ||
            (k === 'view' && !!batch && batch.files.length > 0);
          return (
            <li
              key={k}
              className={view === k ? 'on' : ''}
              style={canJump ? { cursor: 'pointer' } : undefined}
              onClick={() => {
                if (!canJump) return;
                if (k === 'view' && !activeFileId && batch?.files[0]) {
                  setActiveFileIndex(0);
                }
                setView(k);
              }}
            >
              {stepNames[k]}
            </li>
          );
        })}
        {user && (
          <li
            id="tour-past-uploads"
            key="past"
            className={view === 'past' ? 'on' : ''}
            style={{ cursor: 'pointer' }}
            onClick={async () => {
              setView('past');
              try {
                const bList = await api.listBatches();
                setPastBatches(bList);
              } catch {
                // ignore transient fetch errors
              }
            }}
          >
            Past uploads ({pastBatches.length})
          </li>
        )}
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
            {authMode === 'in' && (
              <div style={{ marginTop: '14px', textAlign: 'center' }}>
                <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '8px' }}>or</div>
                {googleClientId ? (
                  <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '6px' }}>
                    <div
                      id="google-signin-btn"
                      ref={googleBtnRef}
                      style={{
                        borderRadius: '8px',
                        overflow: 'hidden',
                        background: 'var(--bg-elevated, #111827)',
                        border: '1px solid var(--border, #2a3441)',
                        padding: '2px',
                      }}
                    />
                    {googleBlockedNote && (
                      <div style={{ fontSize: '11px', color: '#f59e0b' }}>{googleBlockedNote}</div>
                    )}
                  </div>
                ) : (
                  <button
                    type="button"
                    id="google-signin-fallback"
                    className="sec"
                    style={{ width: '100%' }}
                    onClick={() =>
                      setAuthError('Google Sign-In is not configured yet (missing VITE_GOOGLE_CLIENT_ID / GOOGLE_CLIENT_ID).')
                    }
                  >
                    Continue with Google
                  </button>
                )}
              </div>
            )}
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
              id="tour-upload-area"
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
                  // Collect all FileSystemEntry objects synchronously BEFORE any await (browsers clear dataTransfer.items after await)
                  const entries: any[] = [];
                  for (let i = 0; i < items.length; i++) {
                    const entry = (items[i] as any).webkitGetAsEntry();
                    if (entry) entries.push(entry);
                  }
                  for (const entry of entries) {
                    const res = await traverseFileSystemEntry(entry);
                    extracted.push(...res);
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
              <div id="tour-accepted-types" style={{ marginTop: '10px', fontSize: '11px', color: 'var(--muted)', lineHeight: 1.5 }}>
                <strong>Accepted types:</strong> PDF, JPG/JPEG, PNG, TIF/TIFF, HEIC, WEBP, BMP, DOCX, DOC, RTF, ODT, XLSX, XLS, CSV, TSV, ODS, TXT, MD, EML, MSG, PPTX, PPT, HTML, XML, JSON, ZIP (max 50 MB/file, 500 files/batch, 500 MB total).
              </div>
            </div>

            {/* PREVIEW BEFORE UPLOAD (Requirements 4 & 5) */}
            {showPreview && (stagedFiles.length > 0 || skippedFiles.length > 0) && (() => {
              const foldersCount = new Set(stagedFiles.map((f) => f.folder)).size;
              return (
                <div className="card" style={{ marginTop: '1.5rem', marginBottom: '1.5rem' }}>
                  <h2 style={{ marginTop: 0, fontSize: '1.1rem' }}>
                    {stagedFiles.length} file{stagedFiles.length === 1 ? '' : 's'} found in {foldersCount} folder{foldersCount === 1 ? '' : 's'}
                    {skippedFiles.length > 0 ? `, ${skippedFiles.length} skipped (not supported)` : ''}
                  </h2>
                  <div
                    style={{
                      marginBottom: '0.85rem',
                      padding: '8px 12px',
                      borderRadius: '6px',
                      fontSize: '12px',
                      background: exceedsBatchLimit ? 'var(--bad-bg, #fee2e2)' : 'var(--panel)',
                      color: exceedsBatchLimit ? 'var(--bad-fg, #b91c1c)' : 'var(--muted)',
                      border: '1px solid var(--line)',
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: '12px',
                    }}
                  >
                    <span>
                      <strong>Combined batch size:</strong> {(totalStagedBytes / (1024 * 1024)).toFixed(2)} MB / {MAX_BATCH_MB} MB
                    </span>
                    <span>
                      {exceedsBatchLimit
                        ? `Over limit by ${((totalStagedBytes - MAX_BATCH_BYTES) / (1024 * 1024)).toFixed(2)} MB — remove files before uploading`
                        : `${(remainingBatchBytes / (1024 * 1024)).toFixed(2)} MB remaining`}
                    </span>
                  </div>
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
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: '10px',
                      }}
                    >
                      <span>
                        <strong>Unsupported / skipped ({skippedFiles.length}):</strong>{' '}
                        {skippedFiles.map((s) => `${s.name} (${s.reason})`).join(', ')}
                      </span>
                      <button
                        type="button"
                        className="sec"
                        style={{ padding: '2px 8px', fontSize: '11px', whiteSpace: 'nowrap' }}
                        onClick={() => setSkippedFiles([])}
                      >
                        Remove unsupported
                      </button>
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
                      onClick={() => {
                        setIsUploading(false);
                        clearStagedFiles();
                      }}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      id="start-reading-btn"
                      className="pri"
                      onClick={handleStartReading}
                      disabled={isUploading || stagedFiles.length === 0 || exceedsBatchLimit}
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
                            {formatIST(pb.created_at)}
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
              id="export-account-card"
              style={{
                marginTop: '32px',
                padding: '16px 20px',
                borderRadius: '8px',
                backgroundColor: '#0f172a',
                border: '1px solid #334155',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: '16px',
              }}
            >
              <div style={{ maxWidth: '680px' }}>
                <div style={{ fontWeight: 600, fontSize: '14px', color: '#f8fafc', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span>💾</span>
                  <span>Account Backup & Free PostgreSQL 30-Day Notice</span>
                </div>
                <div style={{ fontSize: '13px', color: '#cbd5e1', marginTop: '4px', lineHeight: 1.4 }}>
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

        {/* PAST UPLOADS SCREEN */}
        {view === 'past' && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px', marginBottom: '12px' }}>
              <div>
                <h1>Past uploads</h1>
                <p className="sub">All batches and files uploaded by {user?.email || 'your account'}.</p>
              </div>
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                {pastBatches.length > 0 && (
                  <button
                    className="btn"
                    style={{ color: '#ef4444', borderColor: 'rgba(239, 68, 68, 0.4)' }}
                    disabled={deletingBatchId === '__ALL__'}
                    onClick={() => {
                      setDeleteAllConfirmText('');
                      setDeleteAllConfirmOpen(true);
                    }}
                  >
                    {deletingBatchId === '__ALL__' ? 'Deleting all...' : 'Delete all batches'}
                  </button>
                )}
                <button className="btn" onClick={() => setView('dash')}>
                  + New upload
                </button>
              </div>
            </div>
            {sendSuccess && !sendBatchTarget && (
              <div style={{ marginBottom: '12px', padding: '10px 14px', borderRadius: '6px', backgroundColor: 'rgba(34,197,94,0.12)', border: '1px solid rgba(34,197,94,0.35)', color: '#22c55e', fontSize: '13px', fontWeight: 600 }}>
                {sendSuccess}
              </div>
            )}
            {pastBatches.length === 0 ? (
              <div className="card">
                {batchHistory.length === 0 ? (
                  <p className="sub">You have not uploaded anything yet.</p>
                ) : (
                  <p className="sub" style={{ color: '#fbbf24' }}>
                    {(() => {
                      const expiredOnly = batchHistory.filter((h) => h.outcome === 'expired');
                      const dates = Array.from(
                        new Set(batchHistory.map((h) => formatIST(h.deleted_at).split(',')[0]))
                      ).join(', ');
                      if (expiredOnly.length === batchHistory.length) {
                        return `Your ${batchHistory.length} uploads expired and were deleted on ${dates}.`;
                      }
                      return `Your ${batchHistory.length} previous uploads were removed (${dates}). See history below.`;
                    })()}
                  </p>
                )}
              </div>
            ) : (
              <div className="tw">
                <table>
                  <thead>
                    <tr>
                      <th>Batch</th>
                      <th>Uploaded files</th>
                      <th>Status</th>
                      <th>Created</th>
                      <th>Took</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pastBatches.map((pb) => {
                      const fnames: string[] = Array.isArray(pb.file_names) ? pb.file_names : [];
                      const previewNames = fnames.slice(0, 6);
                      const extraCount = fnames.length - previewNames.length;
                      return (
                        <tr key={pb.id}>
                          <td style={{ fontWeight: 600 }}>{pb.name}</td>
                          <td style={{ maxWidth: '420px' }}>
                            {fnames.length > 0 ? (
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                                {previewNames.map((fn, idx) => (
                                  <span
                                    key={idx}
                                    style={{
                                      fontSize: '11px',
                                      padding: '2px 6px',
                                      borderRadius: '4px',
                                      backgroundColor: 'rgba(148, 163, 184, 0.14)',
                                      border: '1px solid rgba(148, 163, 184, 0.25)',
                                    }}
                                  >
                                    {fn}
                                  </span>
                                ))}
                                {extraCount > 0 && (
                                  <span style={{ fontSize: '11px', color: 'var(--muted)' }}>
                                    +{extraCount} more
                                  </span>
                                )}
                              </div>
                            ) : (
                              <span style={{ color: 'var(--muted)' }}>{pb.file_count} files</span>
                            )}
                          </td>
                          <td>
                            {pb.done_count ?? 0}/{pb.file_count} done
                            {(pb.failed_count ?? 0) > 0 ? ` (${pb.failed_count} failed)` : ''}
                            {pb.expires_at && (
                              <div style={{ marginTop: '4px', padding: '4px 6px', borderRadius: '4px', backgroundColor: 'rgba(245,158,11,0.16)', color: '#fbbf24', fontSize: '11px' }}>
                                Expires on {formatIST(pb.expires_at)}
                                {pb.expiry_warning_days != null && (
                                  <>
                                    {' · '}
                                    <button
                                      type="button"
                                      className="link"
                                      style={{ fontSize: '11px', textDecoration: 'underline' }}
                                      onClick={() => api.downloadBatchZip(pb.id, `${pb.name || 'batch'}.zip`).catch((e) => alert(e?.message || 'Download failed'))}
                                    >
                                      Export ZIP
                                    </button>
                                    {pb.allow_user_extend && (
                                      <>
                                        {' · '}
                                        <button
                                          type="button"
                                          className="link"
                                          style={{ fontSize: '11px', textDecoration: 'underline' }}
                                          onClick={async () => {
                                            try {
                                              await api.extendBatchRetention(pb.id);
                                              await loadPastBatches();
                                            } catch (e: any) {
                                              alert(e?.message || 'Failed to extend');
                                            }
                                          }}
                                        >
                                          Extend
                                        </button>
                                      </>
                                    )}
                                  </>
                                )}
                              </div>
                            )}
                          </td>
                          <td style={{ whiteSpace: 'nowrap' }}>{formatIST(pb.created_at)}</td>
                          <td style={{ fontWeight: 600, whiteSpace: 'nowrap' }}>{pb.duration_sec != null ? formatDuration(pb.duration_sec) : '—'}</td>
                          <td style={{ whiteSpace: 'nowrap', verticalAlign: 'middle' }}>
                            <div style={{ display: 'inline-flex', gap: '12px', alignItems: 'center' }}>
                              <button
                                className="link"
                                disabled={openingBatchId === pb.id}
                                onClick={() => openBatch(pb.id)}
                              >
                                {openingBatchId === pb.id ? 'Opening...' : 'Open'}
                              </button>
                              <button
                                className="link"
                                style={{ color: '#ef4444' }}
                                disabled={deletingBatchId === pb.id}
                                onClick={async () => {
                                  setDeletingBatchId(pb.id);
                                  try {
                                    await api.deleteBatch(pb.id);
                                    await loadPastBatches();
                                    if (currentBatchId === pb.id) {
                                      setBatch(null);
                                      setCurrentBatchId(null);
                                    }
                                  } catch (err: any) {
                                    alert(err?.message || 'Failed to delete batch');
                                  } finally {
                                    setDeletingBatchId(null);
                                  }
                                }}
                              >
                                {deletingBatchId === pb.id ? 'Deleting...' : 'Delete'}
                              </button>
                              <button
                                className="link"
                                type="button"
                                onClick={() => {
                                  const inc = typeof pb.incomplete_files_count === 'number'
                                    ? pb.incomplete_files_count
                                    : Math.max(0, (pb.file_count || 0) - (pb.done_count || 0));
                                  setSendBatchTarget({ id: pb.id, name: pb.name, incompleteCount: inc });
                                  setSendEmail('');
                                  setSendPassword('');
                                  setSendShowPassword(false);
                                  setSendError('');
                                  setSendSuccess('');
                                  setEmailVerifyState(null);
                                  setSendAnyway(false);
                                  setSendRequireConfirm(false);
                                  setSendConfirmCodeSent(false);
                                  setSendConfirmCode('');
                                }}
                              >
                                Send
                              </button>
                            </div>
                            {pb.last_sent_to && pb.last_sent_at && (
                              <div
                                style={{
                                  fontSize: '11px',
                                  color:
                                    pb.last_sent_status === 'Delivered'
                                      ? '#22c55e'
                                      : pb.last_sent_status === 'Hard bounce' || pb.last_sent_status === 'Blocked' || pb.last_sent_status === 'Spam complaint'
                                        ? '#ef4444'
                                        : pb.last_sent_status === 'Soft bounce'
                                          ? '#f59e0b'
                                          : 'var(--muted)',
                                  marginTop: '4px',
                                  whiteSpace: 'normal',
                                }}
                              >
                                {pb.last_sent_status === 'Delivered'
                                  ? `Delivered to ${pb.last_sent_to} on ${formatIST(pb.last_delivered_at || pb.last_sent_at)}`
                                  : pb.last_sent_status === 'Hard bounce'
                                    ? `Bounced: address not found (${pb.last_sent_to})`
                                    : pb.last_sent_status && pb.last_sent_status !== 'Accepted'
                                      ? `${pb.last_sent_status} (${pb.last_sent_to})${pb.last_sent_detail ? `: ${pb.last_sent_detail}` : ''}`
                                      : `Accepted for ${pb.last_sent_to} on ${formatIST(pb.last_sent_at)}`}
                              </div>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {batchHistory.length > 0 && (
              <div style={{ marginTop: '24px' }}>
                <h2 style={{ fontSize: '15px', color: 'var(--muted)', marginBottom: '8px' }}>
                  Expired & Deleted Batch History ({batchHistory.length})
                </h2>
                <div className="tw" style={{ opacity: 0.7 }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Batch</th>
                        <th>Uploaded</th>
                        <th>Files</th>
                        <th>Status</th>
                        <th>Reason</th>
                      </tr>
                    </thead>
                    <tbody>
                      {batchHistory.map((h) => (
                        <tr key={h.id}>
                          <td>{h.batch_name}</td>
                          <td>{h.uploaded_at ? formatIST(h.uploaded_at) : '—'}</td>
                          <td>{h.file_count} files</td>
                          <td>{h.status_summary}</td>
                          <td>{h.reason_text}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {deleteAllConfirmOpen && (
              <div
                style={{
                  position: 'fixed',
                  inset: 0,
                  backgroundColor: 'rgba(15, 23, 42, 0.72)',
                  zIndex: 9999,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  padding: '16px',
                }}
                onClick={() => setDeleteAllConfirmOpen(false)}
              >
                <div className="card" style={{ width: '100%', maxWidth: '440px', padding: '20px' }} onClick={(e) => e.stopPropagation()}>
                  <h3 style={{ marginTop: 0, color: '#ef4444' }}>Confirm Delete All Batches</h3>
                  <p className="sub">
                    This will permanently remove <strong>{pastBatches.length} batches</strong> and{' '}
                    <strong>{pastBatches.reduce((acc, b) => acc + (b.file_count || 0), 0)} files</strong> (including all personal information).
                  </p>
                  <label className="f" htmlFor="delete-all-confirm-input">
                    Type <strong>DELETE ALL</strong> to confirm
                  </label>
                  <input
                    id="delete-all-confirm-input"
                    value={deleteAllConfirmText}
                    onChange={(e) => setDeleteAllConfirmText(e.target.value)}
                    placeholder="DELETE ALL"
                  />
                  <div style={{ display: 'flex', gap: '10px', justifyContent: 'flex-end', marginTop: '14px' }}>
                    <button type="button" className="sec" onClick={() => setDeleteAllConfirmOpen(false)}>
                      Cancel
                    </button>
                    <button
                      type="button"
                      id="delete-all-confirm-btn"
                      className="pri"
                      style={{ backgroundColor: '#ef4444' }}
                      disabled={deleteAllConfirmText.trim() !== 'DELETE ALL' || deletingBatchId === '__ALL__'}
                      onClick={async () => {
                        setDeletingBatchId('__ALL__');
                        try {
                          await api.clearAllBatches(deleteAllConfirmText.trim());
                          setDeleteAllConfirmOpen(false);
                          await loadPastBatches();
                          setBatch(null);
                          setCurrentBatchId(null);
                          clearLocalPreviewCaches();
                        } catch (err: any) {
                          alert(err?.message || 'Failed to delete all batches');
                        } finally {
                          setDeletingBatchId(null);
                        }
                      }}
                    >
                      {deletingBatchId === '__ALL__' ? 'Deleting all...' : 'Delete all batches'}
                    </button>
                  </div>
                </div>
              </div>
            )}

            {sendBatchTarget && (
              <div
                style={{
                  position: 'fixed',
                  inset: 0,
                  backgroundColor: 'rgba(15, 23, 42, 0.72)',
                  zIndex: 9999,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  padding: '16px',
                }}
                onClick={() => {
                  if (!sendBusy) {
                    setSendBatchTarget(null);
                    setSendPassword('');
                  }
                }}
              >
                <div
                  className="card"
                  style={{ width: '100%', maxWidth: '460px', padding: '20px' }}
                  onClick={(e) => e.stopPropagation()}
                >
                  <h3 style={{ marginTop: 0, marginBottom: '6px' }}>Send Personal Information PDF</h3>
                  <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '10px' }}>
                    {sendBatchTarget.name}
                  </div>
                  {(sendBatchTarget.incompleteCount || 0) > 0 && (
                    <div
                      style={{
                        backgroundColor: 'rgba(245, 158, 11, 0.14)',
                        border: '1px solid rgba(245, 158, 11, 0.45)',
                        color: '#fbbf24',
                        borderRadius: '6px',
                        padding: '8px 10px',
                        fontSize: '12px',
                        marginBottom: '12px',
                      }}
                    >
                      ⚠ {sendBatchTarget.incompleteCount} {sendBatchTarget.incompleteCount === 1 ? 'file' : 'files'} could not be read, so this report is incomplete.
                    </div>
                  )}
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                    <div>
                      <label className="f" htmlFor="send-pdf-email">Email address</label>
                      <input
                        id="send-pdf-email"
                        name="send_pdf_email"
                        type="email"
                        autoComplete="off"
                        placeholder="recipient@example.com"
                        value={sendEmail}
                        onChange={(e) => {
                          setSendEmail(e.target.value);
                          setEmailVerifyState(null);
                          setSendAnyway(false);
                          setSendConfirmCodeSent(false);
                        }}
                        onBlur={async () => {
                          const em = sendEmail.trim();
                          if (!em) return;
                          if (emailVerifyState?.checkedEmail === em && !emailVerifyState?.checking) return;
                          setEmailVerifyState({ checking: true, checkedEmail: em });
                          setSendError('');
                          try {
                            const vr = await api.verifyRecipientEmail(em);
                            setEmailVerifyState({ checking: false, checkedEmail: em, ...vr });
                          } catch (err: any) {
                            setEmailVerifyState({
                              checking: false,
                              checkedEmail: em,
                              status: 'undeliverable',
                              message: err?.message || 'Enter a valid email address.',
                              can_send: false,
                            });
                          }
                        }}
                        disabled={sendBusy}
                      />
                      {emailVerifyState && (
                        <div style={{ marginTop: '5px', fontSize: '12px' }}>
                          {emailVerifyState.checking ? (
                            <span style={{ color: 'var(--muted)' }}>Checking…</span>
                          ) : (
                            <div>
                              <div
                                style={{
                                  fontWeight: 600,
                                  color:
                                    emailVerifyState.status === 'deliverable'
                                      ? '#22c55e'
                                      : emailVerifyState.status === 'unknown'
                                        ? '#94a3b8'
                                        : '#ef4444',
                                }}
                              >
                                {emailVerifyState.message}
                              </div>
                              {emailVerifyState.suggestion && (
                                <div style={{ marginTop: '4px', color: '#38bdf8' }}>
                                  Did you mean{' '}
                                  <button
                                    type="button"
                                    className="link"
                                    style={{ fontSize: '12px', textDecoration: 'underline' }}
                                    onClick={async () => {
                                      const fixed = emailVerifyState.suggestion!;
                                      setSendEmail(fixed);
                                      setEmailVerifyState({ checking: true, checkedEmail: fixed });
                                      try {
                                        const vr = await api.verifyRecipientEmail(fixed);
                                        setEmailVerifyState({ checking: false, checkedEmail: fixed, ...vr });
                                      } catch (err: any) {
                                        setEmailVerifyState({
                                          checking: false,
                                          checkedEmail: fixed,
                                          status: 'undeliverable',
                                          message: err?.message || 'Invalid email.',
                                          can_send: false,
                                        });
                                      }
                                    }}
                                  >
                                    {emailVerifyState.suggestion}
                                  </button>
                                  ?
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      )}
                      <div style={{ fontSize: '11px', color: 'var(--muted)', marginTop: '4px', display: 'flex', alignItems: 'center', gap: '4px' }}>
                        <span aria-hidden="true">ⓘ</span>
                        <span>
                          To check that the address exists, only the email address is sent to{' '}
                          {emailVerifyState?.provider || 'Abstract API Email Validation'}.
                        </span>
                      </div>
                    </div>
                    <div>
                      <label className="f" htmlFor="send-pdf-password">Password</label>
                      <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                        <input
                          id="send-pdf-password"
                          name="send_pdf_password"
                          type={sendShowPassword ? 'text' : 'password'}
                          autoComplete="new-password"
                          placeholder="At least 8 characters"
                          value={sendPassword}
                          onChange={(e) => setSendPassword(e.target.value)}
                          disabled={sendBusy}
                          style={{ flex: 1 }}
                        />
                        <button
                          type="button"
                          className="sec"
                          style={{ whiteSpace: 'nowrap' }}
                          onClick={() => setSendShowPassword((s) => !s)}
                          disabled={sendBusy}
                        >
                          {sendShowPassword ? 'Hide' : 'Show'}
                        </button>
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--muted)', marginTop: '4px' }}>
                        Strength:{' '}
                        <strong>
                          {sendPassword.length < 8
                            ? 'Weak (min 8 chars required)'
                            : sendPassword.length >= 12 && /[A-Z]/.test(sendPassword) && /[0-9]/.test(sendPassword) && /[^A-Za-z0-9]/.test(sendPassword)
                              ? 'Strong'
                              : 'Fair'}
                        </strong>
                        {' · '}Tell the recipient the password separately; it is not in the email.
                      </div>
                    </div>
                    <div style={{ borderTop: '1px solid var(--border)', paddingTop: '8px' }}>
                      <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', cursor: 'pointer' }}>
                        <input
                          id="send-require-confirm"
                          name="sendRequireConfirm"
                          type="checkbox"
                          checked={sendRequireConfirm}
                          onChange={(e) => {
                            setSendRequireConfirm(e.target.checked);
                            setSendConfirmCodeSent(false);
                            setSendConfirmCode('');
                          }}
                          disabled={sendBusy}
                        />
                        Require recipient to confirm with a 6-digit code
                      </label>
                      {sendRequireConfirm && (
                        <div style={{ display: 'flex', gap: '8px', marginTop: '8px', alignItems: 'center' }}>
                          <button
                            type="button"
                            className="sec"
                            disabled={sendConfirmBusy || sendBusy || !sendEmail.trim()}
                            onClick={async () => {
                              setSendConfirmBusy(true);
                              setSendError('');
                              try {
                                await api.sendRecipientConfirmCode(sendBatchTarget.id, sendEmail.trim());
                                setSendConfirmCodeSent(true);
                              } catch (err: any) {
                                setSendError(err?.message || 'Failed to send confirmation code.');
                              } finally {
                                setSendConfirmBusy(false);
                              }
                            }}
                          >
                            {sendConfirmBusy ? 'Sending code…' : sendConfirmCodeSent ? 'Resend code' : 'Email 6-digit code'}
                          </button>
                          <input
                            id="send-confirm-code"
                            name="sendConfirmCode"
                            type="text"
                            maxLength={6}
                            placeholder="6-digit code"
                            value={sendConfirmCode}
                            onChange={(e) => setSendConfirmCode(e.target.value)}
                            disabled={sendBusy}
                            style={{ width: '130px' }}
                          />
                        </div>
                      )}
                    </div>
                    {sendError && <div className="err">{sendError}</div>}
                    {sendSuccess && (
                      <div style={{ color: '#22c55e', fontSize: '13px', fontWeight: 600 }}>{sendSuccess}</div>
                    )}
                    <div style={{ display: 'flex', gap: '10px', justifyContent: 'flex-end', marginTop: '6px' }}>
                      <button
                        type="button"
                        className="sec"
                        disabled={sendBusy}
                        onClick={() => {
                          setSendBatchTarget(null);
                          setSendPassword('');
                        }}
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        id="send-pdf-submit"
                        className="pri"
                        disabled={
                          sendBusy ||
                          Boolean(emailVerifyState?.checking) ||
                          sendPassword.length < 8 ||
                          emailVerifyState?.can_send === false ||
                          (sendRequireConfirm && sendConfirmCode.trim().length !== 6)
                        }
                        onClick={async () => {
                          if (sendBusy) return;
                          const em = sendEmail.trim();
                          if (!em) {
                            setSendError('Email address is required.');
                            return;
                          }
                          if (/\s/.test(em) || em.includes(',') || em.includes(';') || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(em)) {
                            setSendError('Enter a single valid email address with no spaces.');
                            return;
                          }
                          if (!sendPassword || sendPassword.length < 8) {
                            setSendError('Password must be at least 8 characters.');
                            return;
                          }
                          setSendBusy(true);
                          setSendError('');
                          setSendSuccess('');
                          const pwForRequest = sendPassword;
                          try {
                            const vr = await api.verifyRecipientEmail(em);
                            setEmailVerifyState({ checking: false, checkedEmail: em, ...vr });
                            if (!vr.can_send) {
                              setSendError(vr.message);
                              return;
                            }
                            const res = await api.sendBatchPersonalPdf(sendBatchTarget.id, em, pwForRequest, {
                              require_confirm: sendRequireConfirm,
                              confirm_code: sendRequireConfirm ? sendConfirmCode.trim() : undefined,
                            });
                            setSendSuccess(`Accepted for delivery to ${res.recipient}`);
                            setPastBatches((prev) =>
                              prev.map((pb) =>
                                pb.id === sendBatchTarget.id
                                  ? {
                                      ...pb,
                                      last_sent_to: res.recipient,
                                      last_sent_at: res.sent_at,
                                      last_sent_status: res.delivery_status || 'Accepted',
                                    }
                                  : pb
                              )
                            );
                            setSendPassword('');
                            setSendBatchTarget(null);
                          } catch (err: any) {
                            setSendError(err?.message || 'Failed to send email.');
                          } finally {
                            setSendBusy(false);
                          }
                        }}
                      >
                        {sendBusy ? 'Sending…' : 'Send'}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* 3. READING / PROGRESS SCREEN */}
        {view === 'proc' && batch && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', flexWrap: 'wrap', gap: '0.5rem' }}>
              <h1>Reading your files</h1>
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                {batch.done_count > 0 && (
                  <button
                    type="button"
                    className="pri"
                    onClick={() => setView('results')}
                    style={{ padding: '0.4rem 0.85rem', fontSize: '0.85rem' }}
                  >
                    View Ready Results ({batch.done_count})
                  </button>
                )}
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
              {batch.files.map((f, fIdx) => {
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
                      {formatFileDisplayName(f)}
                      {f.stage === 'Done' && f.type && (
                        <span className="pill" style={{ marginLeft: '8px', fontSize: '11px' }}>
                          {f.type} · {f.fields?.length || 0} details
                        </span>
                      )}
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
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      {f.stage === 'Done' && (
                        <button
                          type="button"
                          style={{ padding: '2px 10px', fontSize: '12px', minHeight: '26px' }}
                          onClick={() => {
                            setActiveFileIndex(fIdx);
                            setView('view');
                          }}
                        >
                          Open
                        </button>
                      )}
                      <span className={`pill ${pillClass}`}>{f.stage}</span>
                    </div>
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
              <div>
                <h1 style={{ margin: 0 }}>Results</h1>
                {(batch as any).expires_at && (
                  <div style={{ fontSize: '12px', color: '#fbbf24', marginTop: '2px' }}>
                    Expires on {formatIST((batch as any).expires_at)}
                  </div>
                )}
              </div>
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
              <button
                type="button"
                style={{ marginRight: '8px' }}
                onClick={() => api.downloadBatchZip(batch.id, `${batch.name || 'batch'}.zip`).catch((e) => alert(e?.message || 'Download failed'))}
              >
                Download ZIP
              </button>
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

            {showCategoriesPanel && (
              <div className="card" style={{ marginBottom: '14px', padding: '14px 16px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginBottom: '10px' }}>
                  <strong style={{ fontSize: '14px' }}>Auto-Discovered Categories</strong>
                  {categoriesData && (
                    <span className="pill" style={{ fontSize: '11px' }}>
                      {categoriesData.categories.length} categories · {categoriesData.embedding_model}
                    </span>
                  )}
                  <span className="sp"></span>
                  {selectedCategoryId && (
                    <button type="button" onClick={() => setSelectedCategoryId(null)}>
                      Show All
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={categoriesLoading}
                    onClick={async () => {
                      setCategoriesLoading(true);
                      try {
                        setCategoriesData(await api.getBatchCategories(batch.id, true));
                      } finally {
                        setCategoriesLoading(false);
                      }
                    }}
                  >
                    {categoriesLoading ? 'Clustering...' : 'Re-cluster'}
                  </button>
                </div>

                {categoriesLoading && <div className="sub">Clustering documents semantically...</div>}
                {!categoriesLoading && categoriesData && (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: '10px' }}>
                    {categoriesData.categories.map((cat) => {
                      const isSelected = selectedCategoryId === cat.id;
                      return (
                        <div
                          key={cat.id}
                          style={{
                            border: isSelected ? '2px solid var(--accent, #4f46e5)' : '1px solid var(--line)',
                            borderRadius: '8px',
                            padding: '10px 12px',
                            background: 'var(--bg)',
                          }}
                        >
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
                            <strong style={{ fontSize: '13px', cursor: 'pointer' }} onClick={() => setSelectedCategoryId(isSelected ? null : cat.id)}>
                              {cat.name}
                            </strong>
                            <span className="pill" style={{ fontSize: '11px' }}>{cat.file_ids.length}</span>
                          </div>
                          <div style={{ fontSize: '11px', color: 'var(--muted)', margin: '6px 0 8px' }}>{cat.description}</div>
                          <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                            <button
                              type="button"
                              style={{ padding: '2px 8px', fontSize: '11px', minHeight: '24px' }}
                              onClick={() => setSelectedCategoryId(isSelected ? null : cat.id)}
                            >
                              {isSelected ? 'Viewing' : 'Open Docs'}
                            </button>
                            <button
                              type="button"
                              style={{ padding: '2px 8px', fontSize: '11px', minHeight: '24px' }}
                              onClick={async () => {
                                const newName = window.prompt('Rename category:', cat.name);
                                if (newName && newName.trim()) {
                                  setCategoriesData(await api.renameBatchCategory(batch.id, cat.id, newName.trim()));
                                }
                              }}
                            >
                              Rename
                            </button>
                            {categoriesData.categories.length > 1 && (
                              <button
                                type="button"
                                style={{ padding: '2px 8px', fontSize: '11px', minHeight: '24px' }}
                                onClick={async () => {
                                  const others = categoriesData.categories.filter((c) => c.id !== cat.id);
                                  const targetName = window.prompt(
                                    `Merge "${cat.name}" into which category? Available:\n${others.map((o) => `- ${o.name}`).join('\n')}`,
                                    others[0]?.name || ''
                                  );
                                  const target = others.find((o) => o.name.toLowerCase() === (targetName || '').trim().toLowerCase());
                                  if (target) {
                                    setCategoriesData(await api.mergeBatchCategories(batch.id, cat.id, target.id));
                                  }
                                }}
                              >
                                Merge
                              </button>
                            )}
                            {cat.file_ids.length > 1 && (
                              <button
                                type="button"
                                style={{ padding: '2px 8px', fontSize: '11px', minHeight: '24px' }}
                                onClick={async () => {
                                  const newName = window.prompt(`Split first document from "${cat.name}" into new category name:`, `${cat.name} (Split)`);
                                  if (newName && newName.trim()) {
                                    setCategoriesData(await api.splitBatchCategory(batch.id, cat.id, [cat.file_ids[0]], newName.trim()));
                                  }
                                }}
                              >
                                Split
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                {selectedCategoryId && categoriesData && (() => {
                  const selCat = categoriesData.categories.find((c) => c.id === selectedCategoryId);
                  if (!selCat) return null;
                  const docs = batch.files.filter((bf) => selCat.file_ids.includes(bf.id));
                  return (
                    <div style={{ marginTop: '10px', paddingTop: '10px', borderTop: '1px solid var(--line)' }}>
                      <strong style={{ fontSize: '12px' }}>Documents in "{selCat.name}":</strong>
                      <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginTop: '6px' }}>
                        {docs.map((doc) => (
                          <button
                            key={doc.id}
                            type="button"
                            style={{ padding: '3px 9px', fontSize: '12px', minHeight: '26px' }}
                            onClick={() => {
                              const idx = batch.files.findIndex((x) => x.id === doc.id);
                              if (idx >= 0) {
                                setActiveFileIndex(idx);
                                setView('view');
                              }
                            }}
                          >
                            {doc.name}
                          </button>
                        ))}
                      </div>
                    </div>
                  );
                })()}
              </div>
            )}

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
                      <div style={{ display: 'inline-flex', gap: '4px', marginRight: '8px' }}>
                        <button
                          type="button"
                          className={personalViewMode === 'files' ? 'pri' : ''}
                          style={{ padding: '4px 10px', minHeight: '28px', fontSize: '12px' }}
                          onClick={() => setPersonalViewMode('files')}
                        >
                          By Document
                        </button>
                        <button
                          type="button"
                          className={personalViewMode === 'individuals' ? 'pri' : ''}
                          style={{ padding: '4px 10px', minHeight: '28px', fontSize: '12px' }}
                          onClick={() => setPersonalViewMode('individuals')}
                        >
                          By Individual ({personalData.person_profiles?.length || 0})
                        </button>
                      </div>
                    )}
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
                    {personalData && (
                      <button
                        type="button"
                        title={revealAllPersonal ? 'Hide all sensitive values' : 'Reveal all sensitive values'}
                        aria-label={revealAllPersonal ? 'Hide all sensitive values' : 'Reveal all sensitive values'}
                        style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}
                        onClick={() => {
                          setRevealAllPersonal((prev) => !prev);
                          setRevealedPersonalKeys({});
                        }}
                      >
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                          <circle cx="12" cy="12" r="3" />
                        </svg>
                        <span>{revealAllPersonal ? 'Hide All' : 'Reveal All'}</span>
                      </button>
                    )}
                  </div>

                  {/* Scrollable Body */}
                  <div style={{ padding: '14px 18px', overflowY: 'auto', flex: 1 }}>
                    {personalLoading && <div className="sub">Loading personal information...</div>}
                    {personalError && <div className="err">{personalError}</div>}
                    {!personalLoading && personalData && personalViewMode === 'individuals' && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                        {(personalData.person_profiles || []).length === 0 ? (
                          <div className="sub">No associated individual profiles detected in this batch.</div>
                        ) : (
                          (personalData.person_profiles || []).map((prof) => (
                            <div
                              key={prof.profile_id}
                              style={{
                                border: '1px solid var(--line)',
                                borderRadius: '8px',
                                padding: '12px 14px',
                                background: 'var(--bg)',
                              }}
                            >
                              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginBottom: '6px' }}>
                                <strong style={{ fontSize: '14px' }}>{prof.display_name}</strong>
                                <span className="pill">{prof.item_count} details</span>
                                <span className="pill">{prof.documents.length} doc{prof.documents.length === 1 ? '' : 's'}</span>
                                {prof.needs_review && (
                                  <span className="pill" style={{ background: '#fef3c7', color: '#92400e' }}>
                                    Needs Review: {prof.review_reason}
                                  </span>
                                )}
                              </div>
                              <div style={{ fontSize: '11px', color: 'var(--muted)', marginBottom: '8px' }}>
                                Documents: {prof.documents.map((d) => d.file_name).join(', ')}
                              </div>
                              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '6px' }}>
                                {prof.items.map((it, idx) => {
                                  const profKey = `prof_${prof.profile_id}_${idx}`;
                                  const isProfRevealed = revealAllPersonal ? revealedPersonalKeys[profKey] !== false : Boolean(revealedPersonalKeys[profKey]);
                                  return (
                                  <div key={`${prof.profile_id}_${idx}`} style={{ fontSize: '12px', padding: '6px 8px', borderRadius: '6px', background: 'var(--panel)', border: '1px solid var(--line)' }}>
                                    <div style={{ color: 'var(--muted)', fontSize: '11px' }}>
                                      {it.personal_category || it.category || 'Identity'} · {it.label || it.type} (p.{it.page})
                                    </div>
                                    <div style={{ fontWeight: 600 }}>
                                      {it.is_sensitive && !isProfRevealed ? it.masked_value : it.value}
                                      {it.is_sensitive && (
                                        <button
                                          type="button"
                                          style={{ marginLeft: '6px', padding: '1px 6px', fontSize: '10px', minHeight: '20px' }}
                                          onClick={() =>
                                            setRevealedPersonalKeys((prev) => ({
                                              ...prev,
                                              [profKey]: !isProfRevealed,
                                            }))
                                          }
                                        >
                                          {isProfRevealed ? 'Hide' : 'Reveal'}
                                        </button>
                                      )}
                                    </div>
                                  </div>
                                  );
                                })}
                              </div>
                            </div>
                          ))
                        )}
                      </div>
                    )}
                    {!personalLoading && personalData && personalViewMode === 'files' && (() => {
                      const CAT_ORDER = ['Identity', 'IDs', 'Contact', 'Address', 'Financial', 'Employment', 'Education', 'Medical', 'Health', 'Relationships', 'Digital identifiers', 'Credentials', 'Biometric', 'Other personal information'];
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
                                      id="personal-doc-add-label"
                                      name="addLabel"
                                      type="text"
                                      placeholder="Label (e.g. Mobile Number)"
                                      value={addLabel}
                                      onChange={(e) => setAddLabel(e.target.value)}
                                      style={{ flex: '1 1 160px', padding: '6px 8px', fontSize: '13px' }}
                                    />
                                    <input
                                      id="personal-doc-add-value"
                                      name="addValue"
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
                                                      const isRevealed = revealAllPersonal ? revealedPersonalKeys[rowKey] !== false : Boolean(revealedPersonalKeys[rowKey]);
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
                                                                id="personal-override-edit-label"
                                                                name="editOverrideLabel"
                                                                type="text"
                                                                value={editingOverride.label}
                                                                onChange={(e) => setEditingOverride({ ...editingOverride, label: e.target.value })}
                                                                style={{ flex: '1 1 130px', padding: '4px 8px', fontSize: '12px' }}
                                                              />
                                                              <input
                                                                id="personal-override-edit-value"
                                                                name="editOverrideValue"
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
                                                                        [rowKey]: !isRevealed,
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
                                    id="personal-ind-add-label"
                                    name="addIndLabel"
                                    type="text"
                                    placeholder="Label (e.g. Mobile Number)"
                                    value={addLabel}
                                    onChange={(e) => setAddLabel(e.target.value)}
                                    style={{ flex: '1 1 160px', padding: '6px 8px', fontSize: '13px' }}
                                  />
                                  <input
                                    id="personal-ind-add-value"
                                    name="addIndValue"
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
                              <strong style={{ fontSize: '14px' }}>{formatFileDisplayName(f)}</strong>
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

                  <h1 style={{ overflowWrap: 'anywhere' }}>{formatFileDisplayName(f)}</h1>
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
                        {(() => {
                      const rawScore = (f as any).type_confidence ?? (f as any).best_guess?.score;
                      return typeof rawScore === 'number' && rawScore > 0
                        ? `${Math.round(rawScore * 100)}% match`
                        : 'Confidence N/A';
                    })()}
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
                        <span style={{ marginLeft: 'auto', fontSize: '11px', color: 'var(--muted)', display: 'inline-flex', alignItems: 'center', gap: '6px' }} title={f.name}>
                          {f.ocr_provider && (
                            <span style={{ padding: '1px 6px', borderRadius: '999px', background: 'rgba(99, 102, 241, 0.10)', color: 'var(--text)', fontSize: '10px', fontWeight: 600 }}>
                              {f.ocr_provider}
                            </span>
                          )}
                          {f.fallback_triggered && (
                            <span style={{ padding: '1px 6px', borderRadius: '999px', background: 'rgba(245, 158, 11, 0.16)', color: '#b45309', fontSize: '10px', fontWeight: 600 }}>
                              Fallback
                            </span>
                          )}
                          <span>{f.name}</span>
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
                              onError={async () => {
                                const cached = serverPreviewCache.get(`${f.id}:${previewPage}`);
                                if (cached && previewObjectUrl === cached) {
                                  setPreviewError('Preview failed');
                                  return;
                                }
                                try {
                                  const fallbackUrl = await fetchAndCacheServerPreview(f.id, previewPage);
                                  setPreviewObjectUrl(fallbackUrl);
                                } catch {
                                  setPreviewError('Preview failed');
                                }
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
                        {(() => {
                          const readList = ((f as any).page_read_info || (f as any).stage_timings?.page_read_info || []) as Array<Record<string, any>>;
                          const pInfo = readList.find((x) => Number(x.page) === previewPage) || readList[0];
                          if (!pInfo) return null;
                          return (
                            <div
                              id="how-this-was-read-card"
                              style={{
                                marginTop: '10px',
                                padding: '10px 12px',
                                borderRadius: '8px',
                                background: '#0f172a',
                                border: '1px solid #334155',
                                color: '#e2e8f0',
                                fontSize: '12px',
                                lineHeight: 1.5,
                              }}
                            >
                              <div style={{ fontWeight: 700, color: '#38bdf8', marginBottom: '4px' }}>
                                How this was read (Page {pInfo.page || previewPage})
                              </div>
                              <div>
                                <strong>Content type:</strong> {pInfo.real_file_type} · <strong>Text layer:</strong> {pInfo.has_text_layer ? 'Yes' : 'No'} · <strong>Page kind:</strong> {pInfo.page_kind}
                              </div>
                              <div>
                                <strong>Reader:</strong> {pInfo.reader_used}{pInfo.escalated ? ' (escalated)' : ''} · <strong>Quality:</strong> {Math.round((pInfo.image_quality_score ?? 1) * 100)}% · <strong>Language:</strong> {pInfo.language || 'unknown'}
                              </div>
                              <div style={{ color: '#cbd5e1' }}>
                                <strong>Orientation:</strong> {pInfo.before_after || `Before: ${pInfo.rotation_degrees ?? 0}° rotated -> After: 0° upright`}
                              </div>
                            </div>
                          );
                        })()}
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
                            const visibleFields = draftFields
                              .map((fld, idx) => ({ fld, idx }))
                              .filter(({ fld }) => pageFilter === 'all' || (fld.page || 1) === pageFilter);

                            return (
                              <div>
                                {(f.page_count || 1) > 1 && (
                                  <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap', marginBottom: '10px' }}>
                                    <span style={{ fontSize: '12px', color: 'var(--muted)' }}>Filter by page:</span>
                                    <select
                                      id="detail-page-filter"
                                      name="pageFilter"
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

                                {visibleFields.length === 0 ? (
                                  <p className="sub">No details extracted.</p>
                                ) : (
                                  <div style={{ overflowX: 'auto', border: '1px solid var(--border)', borderRadius: '6px', marginBottom: '16px' }}>
                                    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px' }}>
                                      <thead>
                                        <tr style={{ background: 'var(--card-hover)', borderBottom: '1px solid var(--border)' }}>
                                          <th style={{ width: '35%', padding: '6px 10px', textAlign: 'left', fontWeight: 600 }}>Label</th>
                                          <th style={{ width: '65%', padding: '6px 10px', textAlign: 'left', fontWeight: 600 }}>Value</th>
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {visibleFields.map(({ fld, idx }) => (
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
                                              <span>{fld.value}</span>
                                            </td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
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
                                api.downloadCorrections('csv').catch((e) => alert(e?.message || 'Export failed'));
                              }}
                              title="Export all user-reviewed corrections as CSV"
                            >
                              📥 Corrections (CSV)
                            </button>
                            <button
                              type="button"
                              className="btn"
                              onClick={() => {
                                api.downloadCorrections('json').catch((e) => alert(e?.message || 'Export failed'));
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

      {adminPanelOpen && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            backgroundColor: 'rgba(15, 23, 42, 0.72)',
            zIndex: 9999,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: '16px',
          }}
          onClick={() => setAdminPanelOpen(false)}
        >
          <div className="card" style={{ width: '100%', maxWidth: '560px', padding: '20px' }} onClick={(e) => e.stopPropagation()}>
            <h3 style={{ marginTop: 0 }}>Admin: Retention, Backups & Disk Health</h3>
            {adminHealth && (
              <div style={{ fontSize: '12px', padding: '10px', borderRadius: '6px', backgroundColor: 'rgba(148,163,184,0.1)', marginBottom: '14px' }}>
                <div>
                  <strong>Disk:</strong> {adminHealth.system.disk_used_gb} / {adminHealth.system.disk_total_gb} GB ({adminHealth.system.disk_pct}%) ·{' '}
                  <strong>Est. capacity:</strong> ~{adminHealth.system.estimated_additional_files_capacity} more files
                </div>
                <div style={{ marginTop: '4px' }}>
                  <strong>Memory:</strong> {adminHealth.system.mem_avail_mb} MB free of {adminHealth.system.mem_total_mb} MB ({adminHealth.system.mem_pct}%)
                </div>
                <div style={{ marginTop: '4px' }}>
                  <strong>Latest Backup:</strong>{' '}
                  {adminHealth.backup_status.healthy
                    ? `✓ ${adminHealth.backup_status.latest} (${adminHealth.backup_status.age_hours}h ago)`
                    : `⚠ ${adminHealth.backup_status.reason}`}
                </div>
                {adminHealth.email_verify_diagnostic && (
                  <div style={{ marginTop: '4px' }}>
                    <strong>Email Verification ({adminHealth.email_verify_diagnostic.provider}):</strong>{' '}
                    {adminHealth.email_verify_diagnostic.key_configured ? 'Key set' : 'Key missing'} ·{' '}
                    {adminHealth.email_verify_diagnostic.detail}
                  </div>
                )}
                <div style={{ marginTop: '8px' }}>
                  <button
                    type="button"
                    className="sec"
                    disabled={adminBusy}
                    onClick={async () => {
                      setAdminBusy(true);
                      setAdminMsg('');
                      try {
                        const r = await api.runAdminBackup();
                        setAdminMsg(`Backup created & verified (${r.size_bytes} bytes).`);
                        setAdminHealth(await api.getAdminSystemHealth());
                      } catch (e: any) {
                        setAdminMsg(e?.message || 'Backup failed');
                      } finally {
                        setAdminBusy(false);
                      }
                    }}
                  >
                    Run Encrypted Backup Now
                  </button>
                </div>
              </div>
            )}

            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              <label className="f">Upload Retention Policy</label>
              <div style={{ display: 'flex', gap: '12px', alignItems: 'center' }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '13px' }}>
                  <input
                    id="admin-retention-until-deleted"
                    name="adminRetentionMode"
                    type="radio"
                    checked={adminRetentionMode === 'until_deleted'}
                    onChange={() => setAdminRetentionMode('until_deleted')}
                  />
                  Keep until deleted
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '13px' }}>
                  <input
                    id="admin-retention-days-mode"
                    name="adminRetentionMode"
                    type="radio"
                    checked={adminRetentionMode === 'days'}
                    onChange={() => setAdminRetentionMode('days')}
                  />
                  Keep for N days:
                </label>
                {adminRetentionMode === 'days' && (
                  <input
                    id="admin-retention-days"
                    name="adminRetentionDays"
                    type="number"
                    min={1}
                    max={3650}
                    value={adminRetentionDays}
                    onChange={(e) => setAdminRetentionDays(e.target.value)}
                    style={{ width: '90px' }}
                  />
                )}
              </div>
              <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '13px' }}>
                <input
                  id="admin-allow-extend"
                  name="adminAllowExtend"
                  type="checkbox"
                  checked={adminAllowExtend}
                  onChange={(e) => setAdminAllowExtend(e.target.checked)}
                />
                Allow users to extend retention before expiry
              </label>
            </div>
            {adminMsg && <div style={{ marginTop: '10px', fontSize: '12px', color: '#22c55e' }}>{adminMsg}</div>}
            <div style={{ display: 'flex', gap: '10px', justifyContent: 'flex-end', marginTop: '16px' }}>
              <button type="button" className="sec" onClick={() => setAdminPanelOpen(false)}>
                Close
              </button>
              <button
                type="button"
                className="pri"
                disabled={adminBusy}
                onClick={async () => {
                  setAdminBusy(true);
                  setAdminMsg('');
                  try {
                    const days = adminRetentionMode === 'days' ? Math.max(1, parseInt(adminRetentionDays, 10) || 30) : null;
                    await api.updateAdminRetention(days, adminAllowExtend);
                    setAdminMsg('Retention policy saved & audit logged.');
                  } catch (e: any) {
                    setAdminMsg(e?.message || 'Failed to save retention policy');
                  } finally {
                    setAdminBusy(false);
                  }
                }}
              >
                Save Policy
              </button>
            </div>
          </div>
        </div>
      )}

      {linkGoogleOpen && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            backgroundColor: 'rgba(15, 23, 42, 0.72)',
            zIndex: 9999,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: '16px',
          }}
          onClick={() => {
            setLinkGoogleOpen(false);
            setLinkGooglePassword('');
          }}
        >
          <div className="card" style={{ width: '100%', maxWidth: '420px', padding: '20px' }} onClick={(e) => e.stopPropagation()}>
            <h3 style={{ marginTop: 0, marginBottom: '6px' }}>Link Google Account</h3>
            <p className="sub" style={{ marginBottom: '12px' }}>
              Confirm your current password, then click Continue with Google to link your verified Google account.
            </p>
            <label className="f" htmlFor="link-google-pw">Current password</label>
            <input
              id="link-google-pw"
              type="password"
              autoComplete="current-password"
              value={linkGooglePassword}
              onChange={(e) => setLinkGooglePassword(e.target.value)}
            />
            <div style={{ marginTop: '12px', display: 'flex', justifyContent: 'center' }}>
              <div
                ref={linkGoogleBtnRef}
                style={{
                  borderRadius: '8px',
                  overflow: 'hidden',
                  background: 'var(--bg-elevated, #111827)',
                  border: '1px solid var(--border, #2a3441)',
                  padding: '2px',
                }}
              />
            </div>
            {linkGoogleError && <div className="err" style={{ marginTop: '10px' }}>{linkGoogleError}</div>}
            {linkGoogleSuccess && (
              <div style={{ color: '#22c55e', fontSize: '13px', fontWeight: 600, marginTop: '10px' }}>
                {linkGoogleSuccess}
              </div>
            )}
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: '14px' }}>
              <button
                type="button"
                className="sec"
                onClick={() => {
                  setLinkGoogleOpen(false);
                  setLinkGooglePassword('');
                }}
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {needsPrivacyChoice && (
        <PrivacyChoiceModal busy={privacyBusy} onChoose={handleSavePrivacy} />
      )}

      {settingsOpen && user && (
        <SettingsModal
          allowExternalAi={user.allow_external_ai !== false}
          busy={privacyBusy}
          onChangePrivacy={handleSavePrivacy}
          onReplayTour={() => {
            setSettingsOpen(false);
            setView('dash');
            setTourStepIdx(0);
            setTourActive(true);
          }}
          onResetTips={() => {
            localStorage.removeItem(`ecm_tips_seen_${user.id}`);
            setUser((prev) => (prev ? { ...prev, tips_seen: {} } : prev));
            setTipsVersion((v) => v + 1);
            api.updateOnboarding({ reset_tips: true }).catch(() => {});
            setSettingsOpen(false);
          }}
          onClose={() => setSettingsOpen(false)}
        />
      )}

      {tourActive && visibleTourSteps.length > 0 && (
        <GuidedTourOverlay
          steps={visibleTourSteps}
          stepIndex={Math.min(tourStepIdx, visibleTourSteps.length - 1)}
          onNext={() => setTourStepIdx((i) => Math.min(visibleTourSteps.length - 1, i + 1))}
          onPrev={() => setTourStepIdx((i) => Math.max(0, i - 1))}
          onSkip={() => completeTour('skipped')}
          onFinish={() => completeTour('completed')}
        />
      )}

      {activeTipKey && (
        <OneTimeTipBanner tipKey={activeTipKey} onDismiss={() => dismissTip(activeTipKey)} />
      )}
    </div>
  );
}
