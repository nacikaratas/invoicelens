'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { API, call, json, type Detail, type FieldOut, type Stats, type Summary } from '../lib/api';

const HEADER: [string, string][] = [
  ['invoice_number', 'Invoice no.'],
  ['issue_date', 'Issue date'],
  ['currency', 'Currency'],
  ['seller.name', 'Seller'],
  ['seller.tax_id', 'Seller VKN'],
  ['buyer.name', 'Buyer'],
  ['buyer.tax_id', 'Buyer VKN'],
  ['net_total', 'Net total'],
  ['vat_total', 'VAT total'],
  ['gross_total', 'Gross total'],
];
const LINE_COLS = ['description', 'quantity', 'unit_price', 'vat_rate', 'total'] as const;

const pct = (n: number) => `${Math.round(n * 100)}%`;
const tone = (c: number) => (c >= 0.85 ? 'hi' : c >= 0.5 ? 'mid' : 'lo');

function ConfBar({ f }: { f: FieldOut | undefined }) {
  if (!f) return <span className="conf none">missing</span>;
  return (
    <span className={`conf ${tone(f.effective_confidence)}`} title={`model ${pct(f.confidence)} · effective ${pct(f.effective_confidence)}`}>
      <i style={{ width: pct(f.effective_confidence) }} />
      <b>{pct(f.effective_confidence)}</b>
    </span>
  );
}

function DocumentView({ inv, focus }: { inv: Detail; focus: string | null }) {
  const isImage = inv.mime_type.startsWith('image/');
  if (isImage) {
    return (
      <div className="doc">
        <div className="imgwrap">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={`${API}/invoices/${inv.id}/document`} alt={`scan of ${inv.filename}`} />
          {Object.entries(inv.fields).map(([path, f]) =>
            f.bbox ? (
              <div
                key={path}
                className={`box ${focus === path ? 'focus' : f.needs_attention ? 'attn' : ''}`}
                style={{ left: pct(f.bbox[0] ?? 0), top: pct(f.bbox[1] ?? 0), width: pct(f.bbox[2] ?? 0), height: pct(f.bbox[3] ?? 0) }}
              />
            ) : null,
          )}
        </div>
      </div>
    );
  }
  const text = inv.raw_text ?? '';
  const needle = focus ? (inv.fields[focus]?.evidence_text ?? inv.fields[focus]?.value ?? '') : '';
  const at = needle ? text.indexOf(needle) : -1;
  return (
    <div className="doc">
      <div className="cap">{inv.mime_type === 'application/pdf' ? 'Text layer of the PDF' : 'Fields read from the UBL XML'}</div>
      <pre className="doctext">
        {at >= 0 ? (
          <>
            {text.slice(0, at)}
            <mark>{needle}</mark>
            {text.slice(at + needle.length)}
          </>
        ) : (
          text
        )}
      </pre>
    </div>
  );
}

export default function Page() {
  const [reviewer, setReviewer] = useState('ayse');
  const [queue, setQueue] = useState<Summary[]>([]);
  const [filter, setFilter] = useState<'needs_review' | 'approved' | 'rejected'>('needs_review');
  const [stats, setStats] = useState<Stats | null>(null);
  const [inv, setInv] = useState<Detail | null>(null);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [focus, setFocus] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    const [q, s] = await Promise.all([call<Summary[]>(`/invoices?status=${filter}`), call<Stats>('/stats')]);
    setQueue(q);
    setStats(s);
  }, [filter]);

  useEffect(() => {
    refresh().catch((e: Error) => setMsg({ kind: 'err', text: e.message }));
  }, [refresh]);

  const open = async (id: string) => {
    const d = await call<Detail>(`/invoices/${id}`);
    setInv(d);
    setEdits({});
    setFocus(null);
    setMsg(null);
  };

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    try {
      await fn();
      await refresh();
    } catch (e) {
      setMsg({ kind: 'err', text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const upload = (file: File) =>
    run(async () => {
      const form = new FormData();
      form.append('file', file);
      const r = await call<{ created: boolean; invoice: Detail }>('/invoices', { method: 'POST', body: form });
      setInv(r.invoice);
      setEdits({});
      setMsg({ kind: 'ok', text: r.created ? `Extracted ${file.name}: ${r.invoice.status.replace('_', ' ')}` : 'Already uploaded: showing the existing invoice' });
    });

  const save = () =>
    run(async () => {
      if (!inv) return;
      const d = await call<Detail>(`/invoices/${inv.id}`, json('PATCH', { version: inv.version, reviewer, corrections: edits }));
      setInv(d);
      setEdits({});
      setMsg({ kind: 'ok', text: 'Corrections saved and re-validated' });
    });

  const decide = (kind: 'approve' | 'reject') =>
    run(async () => {
      if (!inv) return;
      const d = await call<Detail>(`/invoices/${inv.id}/${kind}`, json('POST', { version: inv.version, reviewer, reason: kind === 'reject' ? 'rejected in review' : '' }));
      setInv(d);
      setMsg({ kind: 'ok', text: kind === 'approve' ? 'Approved' : 'Rejected' });
    });

  const claim = () =>
    run(async () => {
      const d = await call<Detail | null>('/review/claim', json('POST', { reviewer }));
      if (d) {
        setInv(d);
        setEdits({});
        setMsg({ kind: 'ok', text: `Leased ${d.filename} to ${reviewer} for 5 minutes (least confident first)` });
      } else setMsg({ kind: 'ok', text: 'Nothing left to review' });
    });

  const seed = () =>
    run(async () => {
      const r = await call<{ loaded: number }>('/demo/seed', { method: 'POST' });
      setMsg({ kind: 'ok', text: `Loaded ${r.loaded} sample invoice(s)` });
    });

  const issueFor = (path: string) => inv?.issues.find((i) => i.paths.includes(path));
  const val = (path: string) => edits[path] ?? inv?.fields[path]?.value ?? '';
  const lineCount = inv ? new Set(Object.keys(inv.fields).filter((p) => p.startsWith('lines.')).map((p) => p.split('.')[1])).size : 0;
  const editable = inv?.status === 'needs_review';
  const dirty = Object.keys(edits).length > 0;
  const errors = inv?.issues.filter((i) => i.severity === 'error').length ?? 0;

  const input = (path: string) => {
    const f = inv?.fields[path];
    const issue = issueFor(path);
    return (
      <input
        aria-label={path}
        className={issue ? (issue.severity === 'error' ? 'bad' : 'warn') : ''}
        value={val(path)}
        disabled={!editable}
        onFocus={() => setFocus(path)}
        onChange={(e) => setEdits({ ...edits, [path]: e.target.value })}
        title={f?.evidence_text ?? ''}
      />
    );
  };

  return (
    <main>
      <header>
        <h1>invoicelens</h1>
        <span className="sub">extract · validate · review</span>
        {stats && (
          <span className="stats">
            <b>{stats.needs_review}</b> to review · <b>{stats.approved}</b> approved ({pct(stats.straight_through_rate)} straight-through) · <b>{stats.human_corrections}</b> human corrections
          </span>
        )}
        <label className="tenant">
          reviewer <input aria-label="reviewer" className="slim" value={reviewer} onChange={(e) => setReviewer(e.target.value)} />
        </label>
      </header>

      <div className="rlayout">
        <aside>
          <section>
            <h2>Upload</h2>
            <div
              className="drop"
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                const f = e.dataTransfer.files[0];
                if (f) void upload(f);
              }}
              onClick={() => fileRef.current?.click()}
            >
              Drop a PDF, photo or UBL XML here
              <input ref={fileRef} type="file" hidden accept=".pdf,.png,.jpg,.jpeg,.xml" onChange={(e) => e.target.files?.[0] && void upload(e.target.files[0])} />
            </div>
            <div className="row">
              <button className="chip" onClick={seed} disabled={busy}>
                Load sample invoices
              </button>
              <button className="chip" onClick={claim} disabled={busy}>
                Claim next to review
              </button>
            </div>
          </section>
          <section>
            <h2>Queue</h2>
            <div className="tabs">
              {(['needs_review', 'approved', 'rejected'] as const).map((s) => (
                <button key={s} className={`tab ${filter === s ? 'on' : ''}`} onClick={() => setFilter(s)}>
                  {s.replace('_', ' ')}
                </button>
              ))}
            </div>
            <ul className="queue">
              {queue.map((q) => (
                <li key={q.id} className={inv?.id === q.id ? 'sel' : ''} onClick={() => void open(q.id)}>
                  <div className="qtop">
                    <b>{q.invoice_number ?? q.filename}</b>
                    <span className={`conf ${tone(q.min_confidence)}`}>
                      <i style={{ width: pct(q.min_confidence) }} />
                      <b>{pct(q.min_confidence)}</b>
                    </span>
                  </div>
                  <div className="qsub">
                    {q.filename} · {q.source}
                    {q.gross_total && ` · ${q.gross_total} ${q.currency ?? ''}`}
                    {q.claimed_by && ` · 🔒 ${q.claimed_by}`}
                  </div>
                </li>
              ))}
              {queue.length === 0 && <li className="note">Nothing here. Load the samples or upload an invoice.</li>}
            </ul>
          </section>
        </aside>

        <div>
          {msg && <div className={`banner ${msg.kind === 'ok' ? 'answered' : 'blocked'}`}>{msg.text}</div>}
          {!inv && (
            <section>
              <h2>Review</h2>
              <p className="note">Pick an invoice from the queue. Low-confidence fields and anything that fails a checksum or an arithmetic rule is highlighted, and the original document shows where each value was read.</p>
            </section>
          )}
          {inv && (
            <>
              <section>
                <div className="rhead">
                  <div>
                    <h2>{inv.filename}</h2>
                    <span className={`pill ${inv.status}`}>{inv.status.replace('_', ' ')}</span>{' '}
                    <span className="note">
                      via {inv.source} · v{inv.version}
                      {inv.reviewed_by && ` · by ${inv.reviewed_by}`}
                    </span>
                  </div>
                  {inv.review_reasons.length > 0 && inv.status === 'needs_review' && <span className="note">Why: {inv.review_reasons.join('; ')}</span>}
                </div>
                {inv.issues.length > 0 && (
                  <ul className="issues">
                    {inv.issues.map((i, n) => (
                      <li key={n} className={i.severity} onClick={() => setFocus(i.paths[0] ?? null)}>
                        <b>{i.severity === 'error' ? '✕' : '!'}</b> {i.message}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
              <div className="split">
                <section>
                  <h2>Original</h2>
                  <DocumentView inv={inv} focus={focus} />
                </section>
                <section>
                  <h2>Extracted fields</h2>
                  <div className="fields">
                    {HEADER.map(([path, label]) => (
                      <div className={`frow ${focus === path ? 'foc' : ''}`} key={path}>
                        <label>{label}</label>
                        {input(path)}
                        <ConfBar f={inv.fields[path]} />
                      </div>
                    ))}
                  </div>
                  <table className="lines">
                    <thead>
                      <tr>
                        <th>#</th>
                        <th>Description</th>
                        <th>Qty</th>
                        <th>Unit price</th>
                        <th>VAT %</th>
                        <th>Total</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Array.from({ length: lineCount }, (_, i) => (
                        <tr key={i}>
                          <td>{i + 1}</td>
                          {LINE_COLS.map((c) => (
                            <td key={c} className={inv.fields[`lines.${i}.${c}`]?.needs_attention ? 'attn' : ''}>
                              {input(`lines.${i}.${c}`)}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {editable && (
                    <div className="actions">
                      <button className="act ghost" disabled={busy || !dirty} onClick={save}>
                        Save corrections
                      </button>
                      <button className="act" disabled={busy || dirty || errors > 0} onClick={() => decide('approve')} title={errors > 0 ? 'Fix the validation errors first' : ''}>
                        Approve
                      </button>
                      <button className="act danger" disabled={busy} onClick={() => decide('reject')}>
                        Reject
                      </button>
                    </div>
                  )}
                </section>
              </div>
            </>
          )}
        </div>
      </div>
    </main>
  );
}
