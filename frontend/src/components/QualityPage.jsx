import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  BarChart3,
  Info,
  Loader2,
  Moon,
  ShieldCheck,
  Sun,
} from 'lucide-react';
import { getPublicQualityReport } from '../services/api';

function formatPct(rate) {
  if (typeof rate !== 'number' || Number.isNaN(rate)) return 'N/A';
  return `${(rate * 100).toFixed(1)}%`;
}

function formatRatio(num, den, rate, undefinedReason) {
  if (typeof num !== 'number' || typeof den !== 'number') return '—';
  if (den === 0 || rate === null || rate === undefined) {
    return (
      <span title={undefinedReason || 'Denominator is 0 (undefined)'}>
        {num}/{den} (N/A)
      </span>
    );
  }
  return `${num}/${den} (${formatPct(rate)})`;
}

function formatPrfCell(val, undefinedReason) {
  if (typeof val !== 'number' || Number.isNaN(val)) {
    return (
      <span className="quality-na-cell" title={undefinedReason || 'Undefined (denominator = 0)'}>
        N/A
      </span>
    );
  }
  return `${(val * 100).toFixed(1)}%`;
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

function formatDatasetTypeLabel(dsType) {
  if (dsType === 'held_out') return 'Held-out Evaluation';
  if (dsType === 'validation') return 'Validation';
  return 'Development';
}

function formatReviewBadge(origin, reviewStatus) {
  if (
    origin === 'synthetic_awaiting_human_review' ||
    reviewStatus === 'awaiting_human_review'
  ) {
    return {
      text: 'Synthetic — Awaiting Human Review',
      cls: 'tag-unclear',
    };
  }
  if (origin === 'hand_labelled_multi_reviewer') {
    return { text: 'Hand-labelled (Multi-Reviewer)', cls: 'tag-approved' };
  }
  if (origin === 'hand_labelled_single_reviewer' || reviewStatus === 'reviewed') {
    return { text: 'Hand-labelled (1 Reviewer)', cls: 'tag-missing' };
  }
  return { text: 'Unreviewed Dataset', cls: 'tag-unclear' };
}

export function QualityPage({ theme, onToggleTheme }) {
  const [report, setReport] = useState(null);
  const [selectedDatasetKey, setSelectedDatasetKey] = useState('development');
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
          if (data?.datasets?.held_out && !data?.datasets?.development) {
            setSelectedDatasetKey('held_out');
          } else {
            setSelectedDatasetKey('development');
          }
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

  const hasDualDatasets = Boolean(
    report?.datasets?.development && report?.datasets?.held_out
  );

  // Active dataset block falls back cleanly to top-level legacy report fields
  const activeBlock =
    (report?.datasets && report.datasets[selectedDatasetKey]) || report || null;

  const firstPass = activeBlock?.summary?.first_pass || null;
  const verified = activeBlock?.summary?.verified || null;
  const primarySummary = verified || firstPass || null;
  const passComparison = activeBlock?.pass_comparison || null;
  const auditorStats = passComparison?.second_pass_auditor || null;
  const perCategory = activeBlock?.per_category || {};
  const fpFn = activeBlock?.fp_fn_breakdown || null;
  const beforeAfter = report?.before_after || null;
  const failures = Array.isArray(activeBlock?.failures) ? activeBlock.failures : [];
  const categoryEntries = Object.entries(activeBlock?.category_counts || {});
  const domainEntries = Object.entries(activeBlock?.domain_counts || {});
  const isInsufficient = Boolean(
    activeBlock?.insufficient_evaluation_data || (activeBlock?.testset_size ?? 0) === 0
  );

  const reviewBadge = activeBlock
    ? formatReviewBadge(activeBlock.dataset_origin, activeBlock.review_status)
    : null;

  const prfRows = primarySummary?.confirmed_prf1
    ? [
        { label: 'Confirmed requirements', data: primarySummary.confirmed_prf1 },
        { label: 'Unclear requirements', data: primarySummary.unclear_prf1 },
        { label: 'Missing decisions', data: primarySummary.missing_prf1 },
        { label: 'Ambiguity detection (span + tag)', data: primarySummary.ambiguity_prf1 },
        { label: 'Conflict detection', data: primarySummary.conflict_prf1 },
        { label: 'Pending dependency detection', data: primarySummary.pending_dependency_prf1 },
      ]
    : [];

  const metricRows = [
    {
      label: 'Evidence validity (pre-drop)',
      fp: firstPass
        ? formatRatio(
            firstPass.evidence_validity?.valid,
            firstPass.evidence_validity?.total,
            firstPass.evidence_validity?.rate,
            firstPass.evidence_validity?.undefined_reason
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.evidence_validity?.valid,
            verified.evidence_validity?.total,
            verified.evidence_validity?.rate,
            verified.evidence_validity?.undefined_reason
          )
        : '—',
    },
    {
      label: 'Ambiguity recall',
      fp: firstPass
        ? formatRatio(
            firstPass.ambiguity_recall?.matched,
            firstPass.ambiguity_recall?.total,
            firstPass.ambiguity_recall?.rate,
            firstPass.ambiguity_recall?.undefined_reason
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.ambiguity_recall?.matched,
            verified.ambiguity_recall?.total,
            verified.ambiguity_recall?.rate,
            verified.ambiguity_recall?.undefined_reason
          )
        : '—',
    },
    {
      label: 'False-flag rate (lower is better)',
      fp: firstPass
        ? formatRatio(
            firstPass.false_flag_rate?.false_flags,
            firstPass.false_flag_rate?.total_returned_unclear,
            firstPass.false_flag_rate?.rate,
            firstPass.false_flag_rate?.undefined_reason
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.false_flag_rate?.false_flags,
            verified.false_flag_rate?.total_returned_unclear,
            verified.false_flag_rate?.rate,
            verified.false_flag_rate?.undefined_reason
          )
        : '—',
    },
    {
      label: 'Conflict recall',
      fp: firstPass
        ? formatRatio(
            firstPass.conflict_recall?.matched,
            firstPass.conflict_recall?.total,
            firstPass.conflict_recall?.rate,
            firstPass.conflict_recall?.undefined_reason
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.conflict_recall?.matched,
            verified.conflict_recall?.total,
            verified.conflict_recall?.rate,
            verified.conflict_recall?.undefined_reason
          )
        : '—',
    },
    {
      label: 'Pending Dependency recall',
      fp: firstPass
        ? formatRatio(
            firstPass.pending_dependency_recall?.matched,
            firstPass.pending_dependency_recall?.total,
            firstPass.pending_dependency_recall?.rate,
            firstPass.pending_dependency_recall?.undefined_reason
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.pending_dependency_recall?.matched,
            verified.pending_dependency_recall?.total,
            verified.pending_dependency_recall?.rate,
            verified.pending_dependency_recall?.undefined_reason
          )
        : '—',
    },
    {
      label: 'Confirmed leakage (target 0)',
      fp: firstPass
        ? formatRatio(
            firstPass.confirmed_leakage?.leaked,
            firstPass.confirmed_leakage?.total_must_not_confirm,
            firstPass.confirmed_leakage?.rate,
            firstPass.confirmed_leakage?.undefined_reason
          )
        : '—',
      vf: verified
        ? formatRatio(
            verified.confirmed_leakage?.leaked,
            verified.confirmed_leakage?.total_must_not_confirm,
            verified.confirmed_leakage?.rate,
            verified.confirmed_leakage?.undefined_reason
          )
        : '—',
    },
    ...(primarySummary?.question_relevance
      ? [
          {
            label: 'Clarification question relevance',
            fp: firstPass
              ? formatRatio(
                  firstPass.question_relevance?.relevant,
                  firstPass.question_relevance?.total,
                  firstPass.question_relevance?.rate,
                  firstPass.question_relevance?.undefined_reason
                )
              : '—',
            vf: verified
              ? formatRatio(
                  verified.question_relevance?.relevant,
                  verified.question_relevance?.total,
                  verified.question_relevance?.rate,
                  verified.question_relevance?.undefined_reason
                )
              : '—',
          },
          {
            label: 'Duplicate question rate (lower is better)',
            fp: firstPass
              ? formatRatio(
                  firstPass.duplicate_question_rate?.duplicates,
                  firstPass.duplicate_question_rate?.total,
                  firstPass.duplicate_question_rate?.rate,
                  firstPass.duplicate_question_rate?.undefined_reason
                )
              : '—',
            vf: verified
              ? formatRatio(
                  verified.duplicate_question_rate?.duplicates,
                  verified.duplicate_question_rate?.total,
                  verified.duplicate_question_rate?.rate,
                  verified.duplicate_question_rate?.undefined_reason
                )
              : '—',
          },
          {
            label: 'Unsupported finding rate (lower is better)',
            fp: firstPass
              ? formatRatio(
                  firstPass.unsupported_finding_rate?.unsupported,
                  firstPass.unsupported_finding_rate?.total,
                  firstPass.unsupported_finding_rate?.rate,
                  firstPass.unsupported_finding_rate?.undefined_reason
                )
              : '—',
            vf: verified
              ? formatRatio(
                  verified.unsupported_finding_rate?.unsupported,
                  verified.unsupported_finding_rate?.total,
                  verified.unsupported_finding_rate?.rate,
                  verified.unsupported_finding_rate?.undefined_reason
                )
              : '—',
          },
        ]
      : []),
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

  const devVsHeldoutMetrics = hasDualDatasets
    ? (() => {
        const dSum =
          report.datasets.development.summary?.verified ||
          report.datasets.development.summary?.first_pass;
        const hSum =
          report.datasets.held_out.summary?.verified ||
          report.datasets.held_out.summary?.first_pass;
        if (!dSum || !hSum) return [];
        return [
          {
            label: 'Sample size',
            dev: `${report.datasets.development.testset_size} requests (Dev — used during tuning)`,
            held: `${report.datasets.held_out.testset_size} requests (Held-out — zero tuning leakage)`,
          },
          {
            label: 'Evidence validity',
            dev: formatPct(dSum.evidence_validity?.rate),
            held: formatPct(hSum.evidence_validity?.rate),
          },
          {
            label: 'Confirmed F1',
            dev: formatPrfCell(dSum.confirmed_prf1?.f1, dSum.confirmed_prf1?.undefined_reason),
            held: formatPrfCell(hSum.confirmed_prf1?.f1, hSum.confirmed_prf1?.undefined_reason),
          },
          {
            label: 'Unclear F1',
            dev: formatPrfCell(dSum.unclear_prf1?.f1, dSum.unclear_prf1?.undefined_reason),
            held: formatPrfCell(hSum.unclear_prf1?.f1, hSum.unclear_prf1?.undefined_reason),
          },
          {
            label: 'Missing decisions F1',
            dev: formatPrfCell(dSum.missing_prf1?.f1, dSum.missing_prf1?.undefined_reason),
            held: formatPrfCell(hSum.missing_prf1?.f1, hSum.missing_prf1?.undefined_reason),
          },
          {
            label: 'Ambiguity detection F1',
            dev: formatPrfCell(dSum.ambiguity_prf1?.f1, dSum.ambiguity_prf1?.undefined_reason),
            held: formatPrfCell(hSum.ambiguity_prf1?.f1, hSum.ambiguity_prf1?.undefined_reason),
          },
          {
            label: 'Conflict detection F1',
            dev: formatPrfCell(dSum.conflict_prf1?.f1, dSum.conflict_prf1?.undefined_reason),
            held: formatPrfCell(hSum.conflict_prf1?.f1, hSum.conflict_prf1?.undefined_reason),
          },
          {
            label: 'Pending dependency F1',
            dev: formatPrfCell(
              dSum.pending_dependency_prf1?.f1,
              dSum.pending_dependency_prf1?.undefined_reason
            ),
            held: formatPrfCell(
              hSum.pending_dependency_prf1?.f1,
              hSum.pending_dependency_prf1?.undefined_reason
            ),
          },
          {
            label: 'Confirmed leakage (target 0)',
            dev: `${dSum.confirmed_leakage?.leaked ?? 0}/${dSum.confirmed_leakage?.total_must_not_confirm ?? 0}`,
            held: `${hSum.confirmed_leakage?.leaked ?? 0}/${hSum.confirmed_leakage?.total_must_not_confirm ?? 0}`,
          },
          {
            label: 'Duplicate question rate',
            dev: formatPct(dSum.duplicate_question_rate?.rate),
            held: formatPct(hSum.duplicate_question_rate?.rate),
          },
        ];
      })()
    : [];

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
                Dataset-scoped evaluation metrics (no live AI calls; not general accuracy)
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
        ) : report && activeBlock ? (
          <>
            {/* Dataset Switcher when both Development & Held-Out datasets are present */}
            {hasDualDatasets && (
              <div
                className="quality-dataset-switcher"
                role="tablist"
                aria-label="Evaluation datasets"
                data-testid="quality-dataset-switcher"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={selectedDatasetKey === 'held_out'}
                  className={`quality-ds-tab ${
                    selectedDatasetKey === 'held_out' ? 'active' : ''
                  }`}
                  onClick={() => setSelectedDatasetKey('held_out')}
                  data-testid="quality-tab-heldout"
                >
                  Held-out Evaluation ({report.datasets.held_out.testset_size})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={selectedDatasetKey === 'development'}
                  className={`quality-ds-tab ${
                    selectedDatasetKey === 'development' ? 'active' : ''
                  }`}
                  onClick={() => setSelectedDatasetKey('development')}
                  data-testid="quality-tab-dev"
                >
                  Development Set ({report.datasets.development.testset_size})
                </button>
              </div>
            )}

            {/* Insufficient Evaluation Data Guard */}
            {isInsufficient && (
              <section
                className="quality-insufficient-banner"
                role="status"
                data-testid="quality-insufficient-data"
              >
                <AlertTriangle size={17} aria-hidden="true" />
                <div>
                  <strong>Insufficient evaluation data</strong>
                  <p>
                    This dataset contains {activeBlock.testset_size} sample(s), which is below the
                    minimum threshold ({activeBlock.min_independent_samples || 15}) required for
                    independent evaluation percentages. Summary percentages are withheld to avoid
                    misleading claims.
                  </p>
                </div>
              </section>
            )}

            {/* Run Metadata */}
            <section className="panel-card quality-meta-card" data-testid="quality-metadata">
              <div className="panel-header">
                <div className="panel-title-group">
                  <BarChart3 size={17} aria-hidden="true" />
                  <h2>
                    Evaluation Run Summary — {formatDatasetTypeLabel(activeBlock.dataset_type)}
                  </h2>
                </div>
                <div className="quality-header-badges">
                  {reviewBadge && (
                    <span className={`tag-badge ${reviewBadge.cls}`} data-testid="quality-review-badge">
                      {reviewBadge.text}
                    </span>
                  )}
                  {report.source_file && (
                    <span className="tag-badge tag-missing">{report.source_file}</span>
                  )}
                </div>
              </div>

              <div className="quality-meta-grid">
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Evaluation Date</span>
                  <strong data-testid="quality-run-date">
                    {formatRunDate(activeBlock.run_date || report.run_date)}
                  </strong>
                </div>
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Model Version</span>
                  <strong data-testid="quality-model">
                    {activeBlock.model || report.model || 'Unknown'}
                  </strong>
                </div>
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Dataset Type &amp; Size</span>
                  <strong data-testid="quality-testset-size">
                    {activeBlock.testset_size}{' '}
                    {activeBlock.review_status === 'awaiting_human_review'
                      ? 'held-out requests (synthetic)'
                      : 'reviewed requests'}
                  </strong>
                </div>
                <div className="quality-stat-box">
                  <span className="quality-stat-label">Dataset / Prompt / Rules</span>
                  <strong data-testid="quality-versions">
                    {activeBlock.dataset_version || 'v1.0'}
                    {activeBlock.prompt_version ? ` · Prompt ${activeBlock.prompt_version}` : ''}
                    {activeBlock.rules_version ? ` · Rules ${activeBlock.rules_version}` : ''}
                  </strong>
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

              {domainEntries.length > 0 && (
                <div className="quality-categories-row" data-testid="quality-domains">
                  <span className="quality-stat-label">Domains:</span>
                  {domainEntries.map(([dom, count]) => (
                    <span key={dom} className="tag-badge tag-missing">
                      {humanizeCategory(dom)}: {count}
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
                <strong>Known Limitations &amp; Honest Scope of These Numbers</strong>
              </div>
              <p>
                {activeBlock.limitations ||
                  'Measured on a small hand-labelled test set reviewed by one reviewer. Results apply only to this test set and must not be read as general accuracy.'}
              </p>
              {report.leakage_check && (
                <p className="quality-matching-note">
                  <strong>Leakage Check:</strong> Verified 0 overlapping IDs and 0 overlapping
                  request texts between Development ({report.leakage_check.dev_count}) and Held-out (
                  {report.leakage_check.heldout_count}) datasets.
                </p>
              )}
              {(activeBlock.matching_rule || report.matching_rule) && (
                <p className="quality-matching-note">
                  <strong>Span Matching Rule:</strong>{' '}
                  {activeBlock.matching_rule || report.matching_rule}
                </p>
              )}
            </section>

            {/* Development vs Held-Out Side-by-Side Comparison */}
            {hasDualDatasets && !isInsufficient && devVsHeldoutMetrics.length > 0 && (
              <section className="panel-card" data-testid="quality-dev-vs-heldout">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <h3>Development vs. Held-Out Comparison</h3>
                  </div>
                  <span className="tag-badge tag-unclear">
                    Dev tuned · Held-out untouched
                  </span>
                </div>
                <div className="quality-table-wrap">
                  <table className="quality-table">
                    <thead>
                      <tr>
                        <th scope="col">Metric</th>
                        <th scope="col">
                          Development ({report.datasets.development.testset_size})
                        </th>
                        <th scope="col">
                          Held-out ({report.datasets.held_out.testset_size})
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {devVsHeldoutMetrics.map((row) => (
                        <tr key={row.label}>
                          <td>{row.label}</td>
                          <td>{row.dev}</td>
                          <td>{row.held}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {/* Precision, Recall & F1 Table */}
            {!isInsufficient && prfRows.length > 0 && (
              <section className="panel-card" data-testid="quality-prf1-section">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <h3>Precision, Recall &amp; F1 Score (Ground-Truth Labels)</h3>
                  </div>
                  <span className="tag-badge tag-missing">
                    Zero denominators marked N/A
                  </span>
                </div>
                <div className="quality-table-wrap">
                  <table className="quality-table" data-testid="quality-prf1-table">
                    <thead>
                      <tr>
                        <th scope="col">Task</th>
                        <th scope="col">TP / FP / FN</th>
                        <th scope="col">Precision</th>
                        <th scope="col">Recall</th>
                        <th scope="col">F1</th>
                      </tr>
                    </thead>
                    <tbody>
                      {prfRows.map(({ label, data }) => (
                        <tr key={label}>
                          <td>{label}</td>
                          <td>
                            {data?.tp ?? 0} / {data?.fp ?? 0} / {data?.fn ?? 0}
                          </td>
                          <td>{formatPrfCell(data?.precision, data?.undefined_reason)}</td>
                          <td>{formatPrfCell(data?.recall, data?.undefined_reason)}</td>
                          <td>
                            <strong>{formatPrfCell(data?.f1, data?.undefined_reason)}</strong>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {/* Three-Stage AI Pass Comparison */}
            {!isInsufficient && auditorStats && (
              <section className="panel-card" data-testid="quality-pass-comparison">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <ShieldCheck size={16} aria-hidden="true" />
                    <h3>Three-Stage AI Pass Comparison (First Pass vs. Auditor vs. Final)</h3>
                  </div>
                </div>
                <div className="quality-before-after-body">
                  <p className="quality-improvement-desc" data-testid="quality-auditor-verdict">
                    <strong>Measured second-pass impact:</strong> {auditorStats.verdict_note}
                  </p>
                  <div className="quality-auditor-grid">
                    <div className="quality-stat-box">
                      <span className="quality-stat-label">Correctly Detected</span>
                      <strong>{auditorStats.correctly_detected_issues}</strong>
                    </div>
                    <div className="quality-stat-box">
                      <span className="quality-stat-label">Newly Detected (Missed by Pass 1)</span>
                      <strong>{auditorStats.newly_detected_issues}</strong>
                    </div>
                    <div className="quality-stat-box">
                      <span className="quality-stat-label">Incorrectly Flagged</span>
                      <strong>{auditorStats.incorrectly_flagged_issues}</strong>
                    </div>
                    <div className="quality-stat-box">
                      <span className="quality-stat-label">Rejected Unsupported</span>
                      <strong>{auditorStats.correctly_rejected_unsupported_findings}</strong>
                    </div>
                    <div className="quality-stat-box">
                      <span className="quality-stat-label">Missed by Both Passes</span>
                      <strong>{auditorStats.issues_missed_by_both_passes}</strong>
                    </div>
                    <div className="quality-stat-box">
                      <span className="quality-stat-label">Errors Introduced by Auditor</span>
                      <strong>{auditorStats.verification_introduced_errors}</strong>
                    </div>
                  </div>
                </div>
              </section>
            )}

            {/* Detailed Metrics Table: First-Pass vs Verified */}
            {!isInsufficient && (
              <section className="panel-card" data-testid="quality-metrics-section">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <h3>
                      Measured Metrics ({formatDatasetTypeLabel(activeBlock.dataset_type)} Set Only)
                    </h3>
                  </div>
                </div>

                <div className="quality-table-wrap">
                  <table className="quality-table" data-testid="quality-metrics-table">
                    <thead>
                      <tr>
                        <th scope="col">Metric</th>
                        <th scope="col">First-pass</th>
                        <th scope="col">Final after verification</th>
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
            )}

            {/* False-Positive & False-Negative Breakdown */}
            {!isInsufficient && fpFn && (
              <section className="panel-card" data-testid="quality-fp-fn">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <h3>False-Positive &amp; False-Negative Breakdown</h3>
                  </div>
                  <div className="quality-header-badges">
                    <span className="tag-badge tag-unclear">
                      FP: {fpFn.total_false_positives}
                    </span>
                    <span className="tag-badge tag-contradiction">
                      FN: {fpFn.total_false_negatives}
                    </span>
                  </div>
                </div>
                <div className="quality-fpfn-grid">
                  <div>
                    <h4 className="quality-subhead">False Positives by Type</h4>
                    {Object.keys(fpFn.false_positives_by_category || {}).length === 0 ? (
                      <p className="quality-empty-failures">None recorded.</p>
                    ) : (
                      <ul className="quality-compact-list">
                        {Object.entries(fpFn.false_positives_by_category).map(([k, v]) => (
                          <li key={k}>
                            <strong>{humanizeCategory(k)}:</strong> {v}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                  <div>
                    <h4 className="quality-subhead">False Negatives by Type</h4>
                    {Object.keys(fpFn.false_negatives_by_category || {}).length === 0 ? (
                      <p className="quality-empty-failures">None recorded.</p>
                    ) : (
                      <ul className="quality-compact-list">
                        {Object.entries(fpFn.false_negatives_by_category).map(([k, v]) => (
                          <li key={k}>
                            <strong>{humanizeCategory(k)}:</strong> {v}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
              </section>
            )}

            {/* Per-Category Results */}
            {!isInsufficient && Object.keys(perCategory).length > 0 && (
              <section className="panel-card" data-testid="quality-per-category">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <h3>Per-Category Results</h3>
                  </div>
                </div>
                <div className="quality-table-wrap">
                  <table className="quality-table">
                    <thead>
                      <tr>
                        <th scope="col">Category</th>
                        <th scope="col">Requests</th>
                        <th scope="col">Confirmed F1</th>
                        <th scope="col">Unclear F1</th>
                        <th scope="col">Missing F1</th>
                        <th scope="col">Leakage</th>
                        <th scope="col">Failures</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(perCategory).map(([cat, stats]) => (
                        <tr key={cat}>
                          <td>{humanizeCategory(cat)}</td>
                          <td>{stats.count}</td>
                          <td>
                            {formatPrfCell(
                              stats.confirmed_prf1?.f1,
                              stats.confirmed_prf1?.undefined_reason
                            )}
                          </td>
                          <td>
                            {formatPrfCell(
                              stats.unclear_prf1?.f1,
                              stats.unclear_prf1?.undefined_reason
                            )}
                          </td>
                          <td>
                            {formatPrfCell(
                              stats.missing_prf1?.f1,
                              stats.missing_prf1?.undefined_reason
                            )}
                          </td>
                          <td>{stats.confirmed_leakage}</td>
                          <td>{stats.failure_count}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {/* Before & After Prompt/Rule Fix (Development set history) */}
            {beforeAfter && selectedDatasetKey === 'development' && !isInsufficient && (
              <section className="panel-card" data-testid="quality-before-after">
                <div className="panel-header">
                  <div className="panel-title-group">
                    <h3>Before &amp; After Prompt / Rule Improvement (Development Set)</h3>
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
                  <h3>Failed Test Examples ({failures.length})</h3>
                </div>
              </div>

              {failures.length === 0 ? (
                <div className="quality-empty-failures">
                  No failures recorded on this dataset run.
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
