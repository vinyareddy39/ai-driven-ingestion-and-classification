/** API client for frontend. */

const rawApiUrl = ((import.meta as any).env?.VITE_API_URL || (import.meta as any).env?.VITE_API_BASE_URL || '').trim().replace(/\/+$/, '');
export let API_BASE = rawApiUrl
  ? (rawApiUrl.endsWith('/api') ? rawApiUrl : `${rawApiUrl}/api`)
  : '/api';

function getAuthHeader(): Record<string, string> {
  const token = localStorage.getItem('token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export interface TourState {
  tour_name?: string;
  version?: number;
  status?: 'completed' | 'skipped';
  updated_at?: string;
}

export interface User {
  id: string;
  name: string;
  email: string;
  role?: string;
  auth_provider?: string;
  google_linked?: boolean;
  allow_external_ai?: boolean | null;
  tour_state?: TourState | null;
  tips_seen?: Record<string, boolean>;
}

export interface EvidenceRecord {
  value?: string;
  category?: string;
  document_id?: string;
  page?: number;
  source_text?: string;
  bbox?: number[] | null;
  ocr_provider?: string;
  ocr_confidence?: number;
  extraction_confidence?: number;
  validation_status?: string;
  validator?: string;
  verification_status?: string;
}

export interface FieldItem {
  id?: string;
  label: string;
  orig_label?: string;
  value: string;
  orig?: string;
  conf?: number;
  val_conf?: number;
  lbl_conf?: number;
  structure_type?: string;
  structure_group?: string;
  structure_confidence?: number;
  region_id?: string;
  section?: string;
  reading_order?: number;
  order?: number;
  reason?: string;
  suggested_label?: string;
  alternatives?: string[];
  hint?: string;
  grounding_span?: any;
  split_suggestion?: any;
  in_more_details?: boolean;
  is_promoted?: boolean;
  src?: string;
  page?: number;
  bbox?: number[] | null;
  is_sensitive?: boolean;
  detector_tag?: string | null;
  masked_value?: string;
  is_unlabelled?: boolean;
  is_edited?: boolean;
  is_personal?: boolean;
  added_by_user?: boolean;
  added_by_app?: boolean;
  override_id?: string | null;
  review?: boolean;
  check_reason?: string | null;
  ocr_alternative?: string | null;
  evidence?: EvidenceRecord | null;
  validation_status?: string | null;
}

export interface RegionItem {
  region_id: string;
  structure_type: string;
  confidence: number;
  bbox: number[];
  reading_order: number;
  page_number: number;
  text?: string;
  column_index?: number;
  metadata?: Record<string, any>;
}

export interface TableArithmeticCheck {
  type: string;
  row_index?: number;
  column?: string;
  status: 'verified' | 'mismatch';
  message: string;
  computed?: number;
  expected?: number;
}

export interface TableItem {
  id?: string;
  page?: number;
  headers: string[];
  rows: Array<Record<string, string>>;
  bbox?: number[] | null;
  arithmetic_checks?: TableArithmeticCheck[];
}

export interface FileItem {
  id: string;
  name: string;
  relative_path?: string;
  page_count?: number;
  personal_count?: number;
  failed_pages?: number[];
  remaining_pages?: number[];
  page_limit_notice?: string | null;
  taking_longer?: boolean;
  type: string;
  cond: string;
  dup?: string;
  status: string;
  stage: string;
  error?: string;
  check_reasons?: string | null;
  document_summary?: string;
  tags?: string[];
  raw_text?: string;
  raw_text_by_page?: Record<string, string>;
  layout_blocks?: any[];
  fields: FieldItem[];
  tables?: TableItem[];
  regions?: RegionItem[];
  ocr_provider?: string;
  fallback_triggered?: boolean;
}

export interface BatchItem {
  id: string;
  name: string;
  created_at?: string;
  file_count: number;
  done_count: number;
  failed_count: number;
  progress_pct: number;
  corrections_count: number;
  personal_file_count?: number;
  files: FileItem[];
}

export interface PersonalDetailItem {
  id?: string;
  override_id?: string | null;
  label?: string;
  type: string;
  value: string;
  masked_value: string;
  is_sensitive: boolean;
  category?: string;
  personal_category?: string;
  person_group?: string | null;
  page: number;
  confidence: number;
  review?: boolean;
  check_reason?: string | null;
  ocr_alternative?: string | null;
  added_by_user?: boolean;
  added_by_app?: boolean;
  is_personal?: boolean;
}

export interface FilePersonalDetails {
  file_id: string;
  file_name: string;
  doc_type: string;
  items: PersonalDetailItem[];
  none_found: boolean;
}

export interface PersonProfile {
  profile_id: string;
  display_name: string;
  documents: Array<{ file_id: string; file_name: string }>;
  items: Array<PersonalDetailItem & { source_file_id?: string; source_file_name?: string }>;
  item_count: number;
  needs_review?: boolean;
  review_reason?: string;
}

export interface BatchPersonalDetailsResponse {
  batch_id: string;
  files_with_personal_count?: number;
  files: FilePersonalDetails[];
  person_profiles?: PersonProfile[];
}

export interface DiscoveredCategory {
  id: string;
  name: string;
  description: string;
  file_ids: string[];
  is_uncertain?: boolean;
  user_modified?: boolean;
}

export interface BatchCategoriesResponse {
  batch_id: string;
  embedding_model: string;
  categories: DiscoveredCategory[];
  file_to_category: Record<string, string>;
}

async function parseJsonSafe(res: Response, fallbackMsg: string): Promise<any> {
  const ct = res.headers.get('content-type') || '';
  if (!ct.includes('application/json')) {
    const text = await res.text().catch(() => '');
    throw new Error(res.status >= 500 ? `Server unavailable (${res.status}). Please retry in a moment.` : (text || fallbackMsg));
  }
  return await res.json();
}

export const api = {
  async register(name: string, email: string, pw: string) {
    const res = await fetch(`${API_BASE}/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, email, password: pw }),
    });
    const data = await parseJsonSafe(res, 'Registration failed');
    if (!res.ok) throw new Error(data.detail || 'Registration failed');
    return data;
  },

  async googleLogin(credential: string, nonce: string) {
    const res = await fetch(`${API_BASE}/auth/google`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ credential, nonce }),
    });
    const data = await parseJsonSafe(res, 'Google sign-in failed');
    if (!res.ok) throw new Error(data.detail || 'Google sign-in failed');
    if (data.token) localStorage.setItem('token', data.token);
    return data;
  },

  async linkGoogleAccount(current_password: string, credential: string, nonce: string) {
    const res = await fetch(`${API_BASE}/auth/link-google`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password, credential, nonce }),
    });
    const data = await parseJsonSafe(res, 'Failed to link Google account');
    if (!res.ok) throw new Error(data.detail || 'Failed to link Google account');
    return data;
  },

  async login(email: string, pw: string) {
    const res = await fetch(`${API_BASE}/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password: pw }),
    });
    const data = await parseJsonSafe(res, 'Login failed');
    if (!res.ok) throw new Error(data.detail || 'Login failed');
    if (data.token) localStorage.setItem('token', data.token);
    return data;
  },

  async logout() {
    try {
      await fetch(`${API_BASE}/logout`, { method: 'POST', headers: getAuthHeader() });
    } finally {
      localStorage.removeItem('token');
    }
  },

  async getMe(): Promise<User | null> {
    const token = localStorage.getItem('token');
    if (!token) return null;
    const res = await fetch(`${API_BASE}/me`, { headers: getAuthHeader() });
    if (!res.ok) {
      localStorage.removeItem('token');
      return null;
    }
    return res.json();
  },

  async updatePrivacyPreference(allow_external_ai: boolean): Promise<{ ok: boolean; allow_external_ai: boolean }> {
    const res = await fetch(`${API_BASE}/me/privacy`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', ...getAuthHeader() },
      body: JSON.stringify({ allow_external_ai }),
    });
    if (!res.ok) throw new Error('Failed to save privacy preference.');
    return res.json();
  },

  async updateOnboarding(payload: {
    tour_status?: 'completed' | 'skipped';
    tour_version?: number;
    tip_key?: string;
    reset_tips?: boolean;
  }): Promise<{ ok: boolean; tour_state: TourState | null; tips_seen: Record<string, boolean> }> {
    const res = await fetch(`${API_BASE}/me/onboarding`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', ...getAuthHeader() },
      body: JSON.stringify({ tour_name: 'welcome_tour', tour_version: 1, ...payload }),
    });
    if (!res.ok) throw new Error('Failed to save onboarding state.');
    return res.json();
  },

  async initBatch(batchName?: string): Promise<{ id: string; name: string }> {
    const formData = new FormData();
    if (batchName) formData.append('batch_name', batchName);
    const res = await fetch(`${API_BASE}/batches`, {
      method: 'POST',
      headers: getAuthHeader(),
      body: formData,
    });
    if (!res.ok) throw new Error('Failed to create batch');
    return res.json();
  },

  async appendBatchFiles(
    batchId: string,
    files: File[],
    relativePaths: string[]
  ): Promise<{ batch_id: string; added_count: number; total_count: number }> {
    // Try direct browser -> Cloudflare R2 presigned upload when STORAGE_BACKEND=s3
    if (files.length > 0) {
      try {
        const first = files[0];
        const probeRes = await fetch(`${API_BASE}/batches/${batchId}/presign`, {
          method: 'POST',
          headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
          body: JSON.stringify({
            filename: first.name,
            size_bytes: first.size,
            content_type: first.type || 'application/octet-stream',
          }),
        });
        if (probeRes.status === 413) {
          throw new Error(await probeRes.text());
        }
        if (probeRes.ok) {
          const firstPresign = await probeRes.json();
          if (firstPresign.direct_upload) {
            let totalCount = 0;
            for (let i = 0; i < files.length; i++) {
              const f = files[i];
              const pInfo =
                i === 0
                  ? firstPresign
                  : await (async () => {
                      const r = await fetch(`${API_BASE}/batches/${batchId}/presign`, {
                        method: 'POST',
                        headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                          filename: f.name,
                          size_bytes: f.size,
                          content_type: f.type || 'application/octet-stream',
                        }),
                      });
                      if (!r.ok) throw new Error(await r.text());
                      return r.json();
                    })();

              let putRetries = 3;
              while (putRetries > 0) {
                const putRes = await fetch(pInfo.upload_url, {
                  method: 'PUT',
                  headers: { 'Content-Type': pInfo.content_type || 'application/octet-stream' },
                  body: f,
                });
                if (putRes.ok) break;
                putRetries--;
                if (putRetries === 0) throw new Error(`Direct upload failed for ${f.name} (${putRes.status})`);
                await new Promise((r) => setTimeout(r, 1000));
              }

              const compRes = await fetch(`${API_BASE}/batches/${batchId}/files/complete`, {
                method: 'POST',
                headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  file_id: pInfo.file_id,
                  object_key: pInfo.object_key,
                  filename: f.name,
                  relative_path: relativePaths[f.name] || f.name,
                }),
              });
              if (!compRes.ok) throw new Error(await compRes.text());
              const compData = await compRes.json();
              totalCount = compData.total_count || totalCount + 1;
            }
            return { batch_id: batchId, added_count: files.length, total_count: totalCount };
          }
        }
      } catch (directErr: any) {
        if (String(directErr?.message || '').includes('500 MB')) throw directErr;
        // Fall back to standard multipart upload when direct R2 upload is unavailable
      }
    }

    const formData = new FormData();
    files.forEach((f) => formData.append('files', f));
    formData.append('relative_paths', JSON.stringify(relativePaths));

    let retries = 3;
    while (retries > 0) {
      try {
        const res = await fetch(`${API_BASE}/batches/${batchId}/files`, {
          method: 'POST',
          headers: getAuthHeader(),
          body: formData,
        });
        if (!res.ok) {
          const errText = await res.text();
          throw new Error(errText || `Failed to append files (${res.status})`);
        }
        return await res.json();
      } catch (err: any) {
        retries--;
        if (retries === 0) throw err;
        await new Promise((r) => setTimeout(r, 1000));
      }
    }
    throw new Error('Upload failed after retries');
  },

  async startBatch(batchId: string): Promise<any> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/start`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to start batch reading');
    return res.json();
  },

  async uploadBatch(files: File[]): Promise<{ id: string; name: string }> {
    const formData = new FormData();
    files.forEach((f) => formData.append('files', f));
    const res = await fetch(`${API_BASE}/batches`, {
      method: 'POST',
      headers: getAuthHeader(),
      body: formData,
    });
    if (!res.ok) {
      if (res.status === 401) {
        localStorage.removeItem('token');
        throw new Error('Your session expired. Please sign in again.');
      }
      const text = await res.text();
      let msg = `Upload failed (${res.status})`;
      try {
        const j = JSON.parse(text);
        if (j.detail) msg = j.detail;
      } catch {
        if (res.status === 413) msg = 'Files too large for proxy. Please upload fewer files at once.';
        else if (res.status >= 500) msg = 'Server connection error. Please try again.';
      }
      throw new Error(msg);
    }
    return res.json();
  },

  async listBatches(): Promise<any[]> {
    const res = await fetch(`${API_BASE}/batches`, { headers: getAuthHeader() });
    if (res.status === 404) return [];
    if (!res.ok) throw new Error(`Failed to load past batches (${res.status})`);
    return res.json();
  },

  async getBatch(id: string): Promise<BatchItem> {
    const res = await fetch(`${API_BASE}/batches/${id}`, { headers: getAuthHeader() });
    if (!res.ok) {
      const err: any = new Error(res.status === 404 ? 'Batch not found (404)' : `Failed to fetch batch (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return res.json();
  },

  async deleteBatch(id: string) {
    const res = await fetch(`${API_BASE}/batches/${id}`, {
      method: 'DELETE',
      headers: getAuthHeader(),
    });
    if (res.status === 404) return { deleted: true };
    if (!res.ok) throw new Error('Failed to delete batch');
    return res.json();
  },

  async clearAllBatches(confirmWord: string = 'DELETE ALL') {
    const res = await fetch(`${API_BASE}/batches?confirm=${encodeURIComponent(confirmWord)}`, {
      method: 'DELETE',
      headers: getAuthHeader(),
    });
    const data = await parseJsonSafe(res, 'Failed to clear batches');
    if (!res.ok) throw new Error(data.detail || 'Failed to clear batches');
    return data;
  },

  async getBatchHistory() {
    const res = await fetch(`${API_BASE}/batches/history`, { headers: getAuthHeader() });
    if (!res.ok) return [];
    return await res.json();
  },

  async extendBatchRetention(batchId: string) {
    const res = await fetch(`${API_BASE}/batches/${batchId}/extend`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    const data = await parseJsonSafe(res, 'Failed to extend retention');
    if (!res.ok) throw new Error(data.detail || 'Failed to extend retention');
    return data;
  },

  async getRetentionPolicy() {
    const res = await fetch(`${API_BASE}/retention`, { headers: getAuthHeader() });
    return await parseJsonSafe(res, 'Failed to load retention policy');
  },

  async updateAdminRetention(retention_days: number | null, allow_user_extend: boolean) {
    const res = await fetch(`${API_BASE}/admin/retention`, {
      method: 'PUT',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ retention_days, allow_user_extend }),
    });
    const data = await parseJsonSafe(res, 'Failed to update retention policy');
    if (!res.ok) throw new Error(data.detail || 'Failed to update retention policy');
    return data;
  },

  async getAdminSystemHealth() {
    const res = await fetch(`${API_BASE}/admin/system-health`, { headers: getAuthHeader() });
    const data = await parseJsonSafe(res, 'Failed to load system health');
    if (!res.ok) throw new Error(data.detail || 'Failed to load system health');
    return data;
  },

  async runAdminBackup() {
    const res = await fetch(`${API_BASE}/admin/backups/run`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    const data = await parseJsonSafe(res, 'Backup failed');
    if (!res.ok) throw new Error(data.detail || 'Backup failed');
    return data;
  },

  async restoreAdminBackup(backup_filename: string) {
    const res = await fetch(`${API_BASE}/admin/backups/restore`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ backup_filename }),
    });
    const data = await parseJsonSafe(res, 'Restore failed');
    if (!res.ok) throw new Error(data.detail || 'Restore failed');
    return data;
  },

  async updateFields(fileId: string, fields: FieldItem[]) {
    const res = await fetch(`${API_BASE}/files/${fileId}/fields`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeader(),
      },
      body: JSON.stringify({ fields }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to save fields');
    return data;
  },

  async updateTables(fileId: string, tables: TableItem[]) {
    const res = await fetch(`${API_BASE}/files/${fileId}/tables`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeader(),
      },
      body: JSON.stringify({ tables }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to save tables');
    return data;
  },

  async getLabelSuggestions(docType?: string): Promise<string[]> {
    const query = docType ? `?doc_type=${encodeURIComponent(docType)}` : '';
    const res = await fetch(`${API_BASE}/label-suggestions${query}`, {
      headers: getAuthHeader(),
    });
    if (!res.ok) return [];
    const data = await res.json();
    return data.suggestions || [];
  },

  async retryFile(fileId: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/retry`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to retry file');
    return data;
  },

  async unlockFile(fileId: string, password: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/unlock`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeader(),
      },
      body: JSON.stringify({ password }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to unlock file');
    return data;
  },

  async retryBatchRateLimited(batchId: string) {
    const res = await fetch(`${API_BASE}/batches/${batchId}/retry-rate-limited`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to retry rate-limited files');
    return data;
  },

  async reclassifyRegion(fileId: string, regionId: string, newStructureType: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/regions/${regionId}/reclassify`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeader(),
      },
      body: JSON.stringify({ new_structure_type: newStructureType }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to reclassify region');
    return data;
  },

  getPageImageUrl(fileId: string, pageNum: number = 1, view: string = 'cleaned'): string {
    return `${API_BASE}/files/${fileId}/page/${pageNum}?view=${encodeURIComponent(view)}`;
  },

  getDownloadUrl(batchId: string): string {
    return `${API_BASE}/batches/${batchId}/download`;
  },

  async downloadBatchZip(batchId: string, filename: string = 'batch_results.zip'): Promise<void> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/download`, {
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to download batch ZIP');
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },

  getCorrectionsExportUrl(format: 'json' | 'csv' = 'csv'): string {
    return `${API_BASE}/corrections/export?format=${format}`;
  },

  async downloadCorrections(format: 'json' | 'csv' = 'csv'): Promise<void> {
    const res = await fetch(`${API_BASE}/corrections/export?format=${format}`, {
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to export corrections');
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `corrections.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },

  async exportCorrections(format: 'json' | 'csv' = 'json') {
    const res = await fetch(`${API_BASE}/corrections/export?format=${format}`, {
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to export corrections');
    return format === 'json' ? await res.json() : await res.text();
  },
  async acceptAllSuggestions(fileId: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/accept-all`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to accept suggestions');
    return await res.json();
  },

  async promoteDetail(fileId: string, fieldId: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/promote-detail`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ field_id: fieldId }),
    });
    if (!res.ok) throw new Error('Failed to promote detail');
    return await res.json();
  },

  async acceptSplit(fileId: string, fieldId: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/accept-split`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ field_id: fieldId }),
    });
    if (!res.ok) throw new Error('Failed to accept split');
    return await res.json();
  },

  async bulkVerifyClean(batchId: string) {
    const res = await fetch(`${API_BASE}/batches/${batchId}/bulk-verify-clean`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to bulk verify clean documents');
    return await res.json();
  },

  async getWorkerHealth(): Promise<{ status: string; workers: any; database: any }> {
    const res = await fetch(`${API_BASE}/health/workers`);
    if (!res.ok) throw new Error('Failed to fetch worker health');
    return await res.json();
  },

  async updateFileType(fileId: string, docType: string): Promise<any> {
    const res = await fetch(`${API_BASE}/files/${fileId}/type`, {
      method: 'PATCH',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeader(),
      },
      body: JSON.stringify({ doc_type: docType }),
    });
    if (!res.ok) throw new Error('Failed to update document type');
    return await res.json();
  },

  async getTaxonomyTypes(): Promise<any> {
    const res = await fetch(`${API_BASE}/taxonomy/types`);
    if (!res.ok) throw new Error('Failed to fetch taxonomy types');
    return await res.json();
  },

  async exportAccountData(): Promise<Blob> {
    const res = await fetch(`${API_BASE}/account/export`, {
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to export account data');
    return await res.blob();
  },

  async getBatchPersonalDetails(batchId: string): Promise<BatchPersonalDetailsResponse> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/personal-details`, {
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to load personal details');
    return await res.json();
  },

  async markPersonalDetail(fileId: string, label: string, value: string, isPersonal: boolean, category = 'Other') {
    const res = await fetch(`${API_BASE}/files/${fileId}/personal-details/mark`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ label, value, is_personal: isPersonal, category }),
    });
    if (!res.ok) throw new Error('Failed to update personal detail');
    return await res.json();
  },

  async addPersonalDetail(fileId: string, label: string, value: string, category = 'Other') {
    const res = await fetch(`${API_BASE}/files/${fileId}/personal-details/add`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ label, value, category }),
    });
    if (!res.ok) throw new Error('Failed to add personal detail');
    return await res.json();
  },

  async editPersonalDetail(fileId: string, overrideId: string, label: string, value: string, category = 'Other') {
    const res = await fetch(`${API_BASE}/files/${fileId}/personal-details/${overrideId}`, {
      method: 'PUT',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ label, value, category }),
    });
    if (!res.ok) throw new Error('Failed to edit personal detail');
    return await res.json();
  },

  async deletePersonalDetail(fileId: string, overrideId: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/personal-details/${overrideId}`, {
      method: 'DELETE',
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to delete personal detail');
    return await res.json();
  },

  async retryFailedPages(fileId: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/retry-pages`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to retry failed pages');
    return await res.json();
  },

  async readRemainingPages(fileId: string) {
    const res = await fetch(`${API_BASE}/files/${fileId}/read-remaining`, {
      method: 'POST',
      headers: getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to read remaining pages');
    return await res.json();
  },

  async getBatchCategories(batchId: string, forceRecompute = false): Promise<BatchCategoriesResponse> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/categories?force_recompute=${forceRecompute ? 'true' : 'false'}`, {
      headers: getAuthHeader(),
    });
    return await parseJsonSafe(res, 'Failed to load discovered categories');
  },

  async renameBatchCategory(batchId: string, categoryId: string, newName: string, newDescription?: string): Promise<BatchCategoriesResponse> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/categories/rename`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ category_id: categoryId, new_name: newName, new_description: newDescription }),
    });
    return await parseJsonSafe(res, 'Failed to rename category');
  },

  async mergeBatchCategories(batchId: string, sourceCategoryId: string, targetCategoryId: string): Promise<BatchCategoriesResponse> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/categories/merge`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ source_category_id: sourceCategoryId, target_category_id: targetCategoryId }),
    });
    return await parseJsonSafe(res, 'Failed to merge categories');
  },

  async splitBatchCategory(batchId: string, categoryId: string, fileIds: string[], newName: string): Promise<BatchCategoriesResponse> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/categories/split`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ category_id: categoryId, file_ids: fileIds, new_name: newName }),
    });
    return await parseJsonSafe(res, 'Failed to split category');
  },

  async verifyRecipientEmail(
    email: string,
    forceRecheck: boolean = false
  ): Promise<{
    email: string;
    status: 'deliverable' | 'undeliverable' | 'no_mx' | 'disposable' | 'unknown' | 'hard_bounced';
    message: string;
    admin_reason?: string;
    suggestion?: string | null;
    can_send: boolean;
    requires_send_anyway: boolean;
    provider: string;
    cached?: boolean;
  }> {
    const res = await fetch(`${API_BASE}/email/verify`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, force_recheck: forceRecheck }),
    });
    const data = await parseJsonSafe(res, 'Failed to verify email address');
    if (!res.ok) throw new Error(data.detail || 'Failed to verify email address');
    return data;
  },

  async sendRecipientConfirmCode(batchId: string, email: string): Promise<{ ok: boolean; recipient: string; expires_in_minutes: number }> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/send-confirm-code`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ email }),
    });
    const data = await parseJsonSafe(res, 'Failed to send confirmation code');
    if (!res.ok) throw new Error(data.detail || 'Failed to send confirmation code');
    return data;
  },

  async sendBatchPersonalPdf(
    batchId: string,
    email: string,
    password: string,
    opts?: { send_anyway?: boolean; require_confirm?: boolean; confirm_code?: string }
  ): Promise<{
    ok: boolean;
    recipient: string;
    item_count: number;
    pdf_size_bytes: number;
    sent_at: string;
    audit_id: string;
    delivery_status: string;
    incomplete_files_count: number;
  }> {
    const res = await fetch(`${API_BASE}/batches/${batchId}/send-personal-pdf`, {
      method: 'POST',
      headers: { ...getAuthHeader(), 'Content-Type': 'application/json' },
      body: JSON.stringify({
        email,
        password,
        send_anyway: Boolean(opts?.send_anyway),
        require_confirm: Boolean(opts?.require_confirm),
        confirm_code: opts?.confirm_code || undefined,
      }),
    });
    const data = await parseJsonSafe(res, 'Failed to send personal information PDF');
    if (!res.ok) throw new Error(data.detail || 'Failed to send personal information PDF');
    return data;
  },
};

export async function pingBackendWithColdStartRetry(
  onWakingUp?: (isWaking: boolean, elapsedSec: number) => void,
  maxWaitSec: number = 65
): Promise<boolean> {
  const startTime = Date.now();

  while ((Date.now() - startTime) < maxWaitSec * 1000) {
    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 6000);
      const res = await fetch(`${API_BASE}/health/workers`, { signal: controller.signal });
      clearTimeout(timeoutId);
      if (res.ok) {
        if (onWakingUp) onWakingUp(false, Math.round((Date.now() - startTime) / 1000));
        return true;
      }
    } catch {
      // Backend may be sleeping / booting up
    }

    const elapsed = Math.round((Date.now() - startTime) / 1000);
    if (elapsed >= 2 && onWakingUp) {
      onWakingUp(true, elapsed);
    }
    await new Promise((resolve) => setTimeout(resolve, 2500));
  }

  if (onWakingUp) onWakingUp(false, Math.round((Date.now() - startTime) / 1000));
  return false;
}
