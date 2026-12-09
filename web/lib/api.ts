export const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export type FieldOut = {
  value: string;
  confidence: number;
  effective_confidence: number;
  source: string;
  evidence_text: string | null;
  bbox: number[] | null;
  needs_attention: boolean;
};
export type Issue = { code: string; severity: 'error' | 'warning'; paths: string[]; message: string };
export type Summary = {
  id: string;
  filename: string;
  status: 'needs_review' | 'approved' | 'rejected';
  source: string;
  min_confidence: number;
  review_reasons: string[];
  seller_tax_id: string | null;
  invoice_number: string | null;
  gross_total: string | null;
  currency: string | null;
  claimed_by: string | null;
  reviewed_by: string | null;
  created_at: string;
};
export type Detail = Summary & {
  mime_type: string;
  version: number;
  fields: Record<string, FieldOut>;
  issues: Issue[];
  raw_text: string | null;
};
export type Stats = {
  total: number;
  needs_review: number;
  approved: number;
  rejected: number;
  auto_approved: number;
  straight_through_rate: number;
  human_corrections: number;
};
export type ApiError = { error: string; message: string };

export async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API}${path}`, init);
  const body = res.status === 204 ? null : await res.json();
  if (!res.ok) throw Object.assign(new Error((body as ApiError).message ?? res.statusText), body);
  return body as T;
}

export const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});
