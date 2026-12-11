export type StepStatus = "PENDING" | "RUNNING" | "DONE" | "FAILED" | "SKIPPED";
export type FindingStatus = "COMPLIANT" | "DISCREPANT" | "NEEDS_REVIEW" | "NOT_CHECKED";

export interface JobSummary {
  id: string;
  status: string;
  reference: string | null;
  created_by: string;
  created_at: string;
  finished_at: string | null;
  bundle_version: string;
  file_count: number;
  finding_counts: Partial<Record<FindingStatus, number>>;
}

export interface JobStep {
  step: string;
  status: StepStatus;
  detail: Record<string, unknown> | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface JobFile {
  id: string;
  role: "LC" | "DOCUMENT";
  declared_type: string | null;
  file_name: string;
  size_bytes: number;
}

export interface JobDetail extends JobSummary {
  presentation_date: string | null;
  source_versions: Record<string, string>;
  master_data_version: string;
  error: string | null;
  steps: JobStep[];
  files: JobFile[];
}

export interface Evidence {
  file_id: string | null;
  document_type: string | null;
  page: number | null;
  quote: string | null;
}

export interface Finding {
  id: string;
  category: "completeness" | "vertical" | "horizontal";
  document_type: string | null;
  document_key: string | null;
  rule_code: string;
  item: string;
  status: FindingStatus;
  severity: string;
  message: string;
  lc_value: unknown;
  document_value: unknown;
  evidence: Evidence[];
  citation: string | null;
  evaluator: string;
  confidence: number | null;
  review?: Review | null;
}

export interface Review {
  verdict: "agree" | "disagree";
  note: string;
  by: string;
  at: string;
  stale?: boolean;
  reviewed_status?: FindingStatus;
}

export interface FieldValue {
  value: unknown;
  page: number | null;
  quote: string | null;
  grounded: boolean;
}

export interface ExtractedDocument {
  id: string;
  file_id: string;
  file_name: string;
  document_type: string;
  page_numbers: number[];
  text_source: string;
  classification: { method: string; confidence: number };
  fields: Record<string, FieldValue>;
  marks: { page: number; marks: string[] }[];
}

export interface Report {
  overall_status: FindingStatus;
  counts: Partial<Record<FindingStatus, number>>;
  steps_failed: string[];
  summary: {
    headline: string;
    narrative: string;
    key_discrepancies: string[];
    review_items: string[];
    recommendation: string;
    generated_by: string;
  };
}

export interface JobResult {
  lc: {
    facts: Record<string, any>;
    required_documents: { key: string; document_type: string; document_name: string | null; jumlah_dokumen: any }[];
    requirements_status: string;
  } | null;
  documents: ExtractedDocument[];
  findings: Finding[];
  report: Report | null;
}

export interface KbVersions {
  bundles: any[];
  sources: any[];
  master_data: any[];
  active: { bundle: string | null; sources: Record<string, string>; master_data: string | null };
}

const USER_KEY = "tm.user";
export const getUser = () => localStorage.getItem(USER_KEY) || "analis";
export const setUser = (u: string) => localStorage.setItem(USER_KEY, u);

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, { ...init, headers: { "X-User": getUser(), ...(init.headers || {}) } });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* respons bukan JSON */
    }
    throw new Error(msg);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  listJobs: () => request<JobSummary[]>("/api/jobs"),
  getJob: (id: string) => request<JobDetail>(`/api/jobs/${id}`),
  getResult: (id: string) => request<JobResult>(`/api/jobs/${id}/result`),
  createJob: (form: FormData) => request<{ id: string }>("/api/jobs", { method: "POST", body: form }),
  rerun: (id: string) => request<{ id: string }>(`/api/jobs/${id}/rerun`, { method: "POST" }),
  fileUrl: (jobId: string, fileId: string) => `/api/jobs/${jobId}/files/${fileId}`,
  documentPages: (jobId: string, docId: string) =>
    request<any>(`/api/jobs/${jobId}/documents/${encodeURIComponent(docId)}/pages`),
  reviewFinding: (jobId: string, findingId: string, verdict: "agree" | "disagree" | null, note = "") =>
    request<{ review: Review | null }>(`/api/jobs/${jobId}/findings/${findingId}/review`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ verdict, note }),
    }),
  kbVersions: () => request<KbVersions>("/api/admin/kb/versions"),
  kbRules: (v: string) => request<any[]>(`/api/admin/kb/bundles/${encodeURIComponent(v)}/rules`),
  kbDiff: (from: string, to: string) =>
    request<any>(`/api/admin/kb/diff?from_version=${encodeURIComponent(from)}&to_version=${encodeURIComponent(to)}`),
  kbCreateBundle: (form: FormData) => request<any>("/api/admin/kb/bundles", { method: "POST", body: form }),
  kbCreateSource: (form: FormData) => request<any>("/api/admin/kb/sources", { method: "POST", body: form }),
  kbCreateMasterData: (form: FormData) => request<any>("/api/admin/kb/master-data", { method: "POST", body: form }),
  kbApprove: (kind: string, v: string, sourceCode?: string) =>
    request<any>(`/api/admin/kb/${kind}/${encodeURIComponent(v)}/approve`, json({ source_code: sourceCode })),
  kbActivate: (kind: string, v: string, sourceCode?: string) =>
    request<any>(`/api/admin/kb/${kind}/${encodeURIComponent(v)}/activate`, json({ source_code: sourceCode })),
  kbDelete: (kind: string, v: string, sourceCode?: string) =>
    request<void>(
      `/api/admin/kb/${kind}/${encodeURIComponent(v)}${sourceCode ? `?source_code=${encodeURIComponent(sourceCode)}` : ""}`,
      { method: "DELETE" },
    ),
  audit: () => request<any[]>("/api/admin/audit"),
};

export const DOC_TYPES = [
  { value: "AUTO", label: "Otomatis" },
  { value: "INVOICE", label: "Commercial Invoice" },
  { value: "BILL_OF_LADING", label: "Bill of Lading" },
  { value: "CERTIFICATE_OF_ORIGIN", label: "Certificate of Origin" },
];

export const DOC_LABEL: Record<string, string> = {
  INVOICE: "Invoice",
  BILL_OF_LADING: "Bill of Lading",
  CERTIFICATE_OF_ORIGIN: "Certificate of Origin",
  OTHER: "Lainnya",
};

export const STEP_LABEL: Record<string, string> = {
  extract_lc: "Ekstraksi LC",
  extract_docs: "Ekstraksi dokumen",
  rule_plan: "Rule plan & kelengkapan",
  vertical: "Validasi vertikal",
  horizontal: "Validasi horizontal",
  summarize: "Ringkasan",
};

export const STATUS_LABEL: Record<FindingStatus, string> = {
  COMPLIANT: "Sesuai",
  DISCREPANT: "Discrepancy",
  NEEDS_REVIEW: "Perlu review",
  NOT_CHECKED: "Tidak dicek",
};
