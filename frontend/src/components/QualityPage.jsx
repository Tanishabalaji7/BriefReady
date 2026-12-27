import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  ArrowLeft,
  BarChart3,
  Info,
  Loader2,
  Moon,
  Sun,
} from 'lucide-react';
import { getPublicQualityReport } from '../services/api';

function formatPct(rate) {
  if (typeof rate !== 'number' || Number.isNaN(rate)) return '—';
  return `${(rate * 100).toFixed(1)}%`;
}

function formatRatio(num, den, rate) {
  if (typeof num !== 'number' || typeof den !== 'number') return '—';
  return `${num}/${den} (${formatPct(rate)})`;
}

function formatRunDate(isoString) {
  if (!isoString) return 'Unknown';
  try {
    return new Date(isoString).toLocaleString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return isoString;
  }
}

function humanizeCategory(cat) {
  return String(cat || '')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function QualityPage({ theme, onToggleTheme }) {
  const [report, setReport] = useState(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      setIsLoading(true);
      setError('');
      try {
        const data = await getPublicQualityReport();
        if (!cancelled) {
          setReport(data);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err?.message || 'Unable to load the quality report.');
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    };
    load();
    return () => {
      cancelled = true;
    };
  }, []);

  const firstPass = report?.summary?.first_pass || null;
  const verified = report?.summary?.verified || null;
  const beforeAfter = report?.before_after || null;
  const failures = Array.isArray(report?.failures) ? report.failures : [];
  const categoryEntries = Object.entries(report?.category_counts || {});

  const metricRows = [
    {
      label: 'Evidence validity (pre-drop)',
      fp: firstPass
        ? formatRatio(
            firstPass.evidence_validity?.valid,
            firstPass.evidence_validity?.total,
            firstPass.evidence_validity?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.evidence_validity?.valid,
            verified.evidence_validity?.total,
            verified.evidence_validity?.rate
          )
        : '—',
    },
    {
      label: 'Ambiguity recall',
      fp: firstPass
        ? formatRatio(
            firstPass.ambiguity_recall?.matched,
            firstPass.ambiguity_recall?.total,
            firstPass.ambiguity_recall?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.ambiguity_recall?.matched,
            verified.ambiguity_recall?.total,
            verified.ambiguity_recall?.rate
          )
        : '—',
    },
    {
      label: 'False-flag rate (lower is better)',
      fp: firstPass
        ? formatRatio(
            firstPass.false_flag_rate?.false_flags,
            firstPass.false_flag_rate?.total_returned_unclear,
            firstPass.false_flag_rate?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.false_flag_rate?.false_flags,
            verified.false_flag_rate?.total_returned_unclear,
            verified.false_flag_rate?.rate
          )
        : '—',
    },
    {
      label: 'Conflict recall',
      fp: firstPass
        ? formatRatio(
            firstPass.conflict_recall?.matched,
            firstPass.conflict_recall?.total,
            firstPass.conflict_recall?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.conflict_recall?.matched,
            verified.conflict_recall?.total,
            verified.conflict_recall?.rate
          )
        : '—',
    },
    {
      label: 'Pending Dependency recall',
      fp: firstPass
        ? formatRatio(
            firstPass.pending_dependency_recall?.matched,
            firstPass.pending_dependency_recall?.total,
            firstPass.pending_dependency_recall?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.pending_dependency_recall?.matched,
            verified.pending_dependency_recall?.total,
            verified.pending_dependency_recall?.rate
          )
        : '—',
    },
    {
      label: 'Confirmed leakage (target 0)',
      fp: firstPass
        ? formatRatio(
            firstPass.confirmed_leakage?.leaked,
            firstPass.confirmed_leakage?.total_must_not_confirm,
            firstPass.confirmed_leakage?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.confirmed_leakage?.leaked,
            verified.confirmed_leakage?.total_must_not_confirm,
            verified.confirmed_leakage?.rate
          )
        : '—',
    },
    {
      label: 'Questions: every open item linked',
      fp: firstPass
        ? formatRatio(
            firstPass.question_checks?.open_items_linked?.linked,
            firstPass.question_checks?.open_items_linked?.total,
            firstPass.question_checks?.open_items_linked?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.question_checks?.open_items_linked?.linked,
            verified.question_checks?.open_items_linked?.total,
            verified.question_checks?.open_items_linked?.rate
          )
        : '—',
    },
    {
      label: 'Questions: one decision per question',
      fp: firstPass
        ? formatRatio(
            firstPass.question_checks?.single_decision_per_question?.passed,
            firstPass.question_checks?.single_decision_per_question?.total,
            firstPass.question_checks?.single_decision_per_question?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.question_checks?.single_decision_per_question?.passed,
            verified.question_checks?.single_decision_per_question?.total,
            verified.question_checks?.single_decision_per_question?.rate
          )
        : '—',
    },
    {
      label: 'Questions: no template wording',
      fp: firstPass
        ? formatRatio(
            firstPass.question_checks?.no_template_wording?.passed,
            firstPass.question_checks?.no_template_wording?.total,
            firstPass.question_checks?.no_template_wording?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.question_checks?.no_template_wording?.passed,
            verified.question_checks?.no_template_wording?.total,
            verified.question_checks?.no_template_wording?.rate
          )
        : '—',
    },
    {
      label: 'Questions: dense priorities (P1..PN)',
      fp: firstPass
        ? formatRatio(
            firstPass.question_checks?.dense_priorities?.passed,
            firstPass.question_checks?.dense_priorities?.total,
            firstPass.question_checks?.dense_priorities?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.question_checks?.dense_priorities?.passed,
            verified.question_checks?.dense_priorities?.total,
            verified.question_checks?.dense_priorities?.rate
          )
        : '—',
    },
    {
      label: 'Questions: contradictions ranked first',
      fp: firstPass
        ? formatRatio(
            firstPass.question_checks?.contradictions_first?.passed,
            firstPass.question_checks?.contradictions_first?.total,
            firstPass.question_checks?.contradictions_first?.rate
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.question_checks?.contradictions_first?.passed,
            verified.question_checks?.contradictions_first?.total,
            verified.question_checks?.contradictions_first?.rate
          )
        : '—',
    },
    {
      label: 'Second-pass: gaps matching expected items',
      fp: '—',
      vf: verified
        ? formatRatio(
            verified.verification_effect?.gaps_matched_expected,
            verified.verification_effect?.gaps_total,
            verified.verification_effect?.gap_match_rate
          )
        : '—',
    },
    {
      label: 'Second-pass: weak verdicts on true issues',
      fp: '—',
      vf: verified
        ? formatRatio(
            verified.verification_effect?.weak_verdicts_truly_unsupported,
            verified.verification_effect?.weak_verdicts_total,
            verified.verification_effect?.weak_precision_rate
          )
        : '—',
    },
  ];

  return (
    <div className="app-shell quality-page-shell" data-testid="quality-page">
      <header className="top-nav">
        <div className="top-nav-inner">
          <div className="brand-group">
            <div className="brand-mark" aria-hidden="true">
              BR
            </div>
            <div>
              <h1 className="brand-title">BriefReady Quality Report</h1>
              <span className="brand-tagline">
                Measured benchmark on reviewed test set (no live AI calls)
              </span>
            </div>
          </div>

          <div className="nav-actions">
            <a href="/" className="nav-btn" style={{ textDecoration: 'none' }}>
              <ArrowLeft size={15} aria-hidden="true" />
              Back to App
            </a>
            <button
              type="button"
              className="nav-btn"
              onClick={onToggleTheme}
              aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`}
              data-testid="quality-theme-toggle"
            >
              {theme === 'light' ? (
                <>
                  <Moon size={15} aria-hidden="true" />
                  Dark
                </>
              ) : (
                <>
                  <Sun size={15} aria-hidden="true" />
                  Light
                </>
              )}
            </button>
          </div>
        </div>
      </header>

      <main className="main-content quality-main">
        {isLoading ? (
          <div className="history-empty-state" data-testid="quality-loading">
            <Loader2 size={22} className="spin" aria-hidden="true" />
            <p>Loading measured evaluation report...</p>
          </div>
        ) : error ? (
          <div className="alert-banner" role="alert" data-testid="quality-error">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
              <AlertCircle size={16} aria-hidden="true" />
              {error}
            </span>
          </div>
        ) : report ? (
          <>
            {/* Run Metadata */}
            <section className="panel-card quality-meta-card" data-testid="quality-metadata">
              <div className="panel-header">
                <div className="panel-title-group">
                  <BarChart3 size={17} aria-hidden="true" />
                  <h2>Evaluation Run Summary</h2>
                </div>
                {report.source_file && (
                  <span className="tag-badge tag-missing">{report.source_file}</span>
                )}
              </div>

              <div className="quality-meta-grid">
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Run Date</span>
                  <strong data-testid="quality-run-date">
                    {formatRunDate(report.run_date)}
                  </strong>
                </div>
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Model</span>
                  <strong data-testid="quality-model">{report.model || 'Unknown'}</strong>
                </div>
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Test-Set Size</span>
                  <strong data-testid="quality-testset-size">
                    {report.testset_size} reviewed requests
                  </strong>
                </div>
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Mode</span>
                  <strong>{report.mode || 'both'}</strong>
                </div>
              </div>

              {categoryEntries.length > 0 && (
                <div className="quality-categories-row" data-testid="quality-categories">
                  <span className="quality-stat-label">Categories:</span>
                  {categoryEntries.map(([cat, count]) => (
                    <span key={cat} className="tag-badge tag-missing">
                      {humanizeCategory(cat)}: {count}
                    </span>
                  ))}
                </div>
              )}
            </section>

            {/* Plain-language Limitations Box */}
            <section
              className="quality-limitations-box"
              aria-label="Evaluation limitations"
              data-testid="quality-limitations"
            >
              <div className="quality-limitations-header">
                <Info size={16} aria-hidden="true" />
                <strong>Limitations &amp; Scope of These Numbers</strong>
              </div>
              <p>
                {report.limitations ||
                  'Measured on a small hand-labelled test set reviewed by one reviewer. Results apply only to this test set and must not be read as general accuracy.'}
              </p>
              {report.matching_rule && (
                <p className="quality-matching-note">
                  <strong>Span Matching Rule:</strong> {report.matching_rule}
                </p>
              )}
            </section>

            {/* Metrics Table: First-Pass vs Verified */}
            <section className="panel-card" data-testid="quality-metrics-section">
              <div className="panel-header">
                <div className="panel-title-group">
                  <h3>Measured Metrics (Test Set Only)</h3>
                </div>
              </div>

              <div className="quality-table-wrap">
                <table className="quality-table" data-testid="quality-metrics-table">
                  <thead>
                    <tr>
                      <th scope="col">Metric</th>
                      <th scope="col">First-pass</th>
                      <th scope="col">Verified</th>
                    </tr>
                  </thead>
                  <tbody>
                    {metricRows.map((row) => (
                      <tr key={row.label}>
                        <td>{row.label}</td>
                        <td>{row.fp}</td>
                        <td>{row.vf}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            {/* Before & After Prompt/Rule Fix */}
            {beforeAfter && (
              <section className="panel-card" data-testid="quality-before-after">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <h3>Before &amp; After Prompt / Rule Improvement</h3>
                  </div>
                </div>
                <div className="quality-before-after-body">
                  <p className="quality-improvement-desc">
                    <strong>Change applied:</strong> {beforeAfter.improvement_description}
                  </p>
                  <div className="quality-table-wrap">
                    <table className="quality-table">
                      <thead>
                        <tr>
                          <th scope="col">Metric ({beforeAfter.mode_compared || 'verified'})</th>
                          <th scope="col">Before</th>
                          <th scope="col">After</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr>
                          <td>Ambiguity recall</td>
                          <td>
                            {formatRatio(
                              beforeAfter.before?.ambiguity_recall?.matched,
                              beforeAfter.before?.ambiguity_recall?.total,
                              beforeAfter.before?.ambiguity_recall?.rate
                            )}
                          </td>
                          <td>
                            {formatRatio(
                              beforeAfter.after?.ambiguity_recall?.matched,
                              beforeAfter.after?.ambiguity_recall?.total,
                              beforeAfter.after?.ambiguity_recall?.rate
                            )}
                          </td>
                        </tr>
                        <tr>
                          <td>False-flag rate</td>
                          <td>
                            {formatRatio(
                              beforeAfter.before?.false_flag_rate?.false_flags,
                              beforeAfter.before?.false_flag_rate?.total_returned_unclear,
                              beforeAfter.before?.false_flag_rate?.rate
                            )}
                          </td>
                          <td>
                            {formatRatio(
                              beforeAfter.after?.false_flag_rate?.false_flags,
                              beforeAfter.after?.false_flag_rate?.total_returned_unclear,
                              beforeAfter.after?.false_flag_rate?.rate
                            )}
                          </td>
                        </tr>
                        <tr>
                          <td>Conflict recall</td>
                          <td>
                            {formatRatio(
                              beforeAfter.before?.conflict_recall?.matched,
                              beforeAfter.before?.conflict_recall?.total,
                              beforeAfter.before?.conflict_recall?.rate
                            )}
                          </td>
                          <td>
                            {formatRatio(
                              beforeAfter.after?.conflict_recall?.matched,
                              beforeAfter.after?.conflict_recall?.total,
                              beforeAfter.after?.conflict_recall?.rate
                            )}
                          </td>
                        </tr>
                        <tr>
                          <td>Pending Dependency recall</td>
                          <td>
                            {formatRatio(
                              beforeAfter.before?.pending_dependency_recall?.matched,
                              beforeAfter.before?.pending_dependency_recall?.total,
                              beforeAfter.before?.pending_dependency_recall?.rate
                            )}
                          </td>
                          <td>
                            {formatRatio(
                              beforeAfter.after?.pending_dependency_recall?.matched,
                              beforeAfter.after?.pending_dependency_recall?.total,
                              beforeAfter.after?.pending_dependency_recall?.rate
                            )}
                          </td>
                        </tr>
                        <tr>
                          <td>Confirmed leakage (target 0)</td>
                          <td>
                            {formatRatio(
                              beforeAfter.before?.confirmed_leakage?.leaked,
                              beforeAfter.before?.confirmed_leakage?.total_must_not_confirm,
                              beforeAfter.before?.confirmed_leakage?.rate
                            )}
                          </td>
                          <td>
                            {formatRatio(
                              beforeAfter.after?.confirmed_leakage?.leaked,
                              beforeAfter.after?.confirmed_leakage?.total_must_not_confirm,
                              beforeAfter.after?.confirmed_leakage?.rate
                            )}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
              </section>
            )}

            {/* Failures Table */}
            <section className="panel-card" data-testid="quality-failures-section">
              <div className="panel-header">
                <div className="panel-title-group">
                  <h3>Recorded Failures ({failures.length})</h3>
                </div>
              </div>

              {failures.length === 0 ? (
                <div className="quality-empty-failures">
                  No failures recorded on this test set run.
                </div>
              ) : (
                <div className="quality-table-wrap">
                  <table className="quality-table" data-testid="quality-failures-table">
                    <thead>
                      <tr>
                        <th scope="col">Request ID</th>
                        <th scope="col">Category</th>
                        <th scope="col">What went wrong</th>
                      </tr>
                    </thead>
                    <tbody>
                      {failures.map((f, idx) => (
                        <tr key={`${f.request_id}-${idx}`}>
                          <td>
                            <span className="item-id-badge">{f.request_id}</span>
                          </td>
                          <td>{humanizeCategory(f.category)}</td>
                          <td>{f.what_went_wrong}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        ) : null}
      </main>
    </div>
  );
}
