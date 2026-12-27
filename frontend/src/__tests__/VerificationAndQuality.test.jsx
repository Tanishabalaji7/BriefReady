import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../App';
import { AnalysisColumns } from '../components/AnalysisColumns';
import { AnalysisSummaryBar } from '../components/AnalysisSummaryBar';
import { VerificationGapsPanel } from '../components/VerificationGapsPanel';
import { QualityPage } from '../components/QualityPage';
import * as api from '../services/api';

const MOCK_QUALITY_REPORT = {
  source_file: '20261226T120000Z.json',
  run_date: '2026-12-26T12:00:00+00:00',
  model: 'gemini-3.5-flash-lite',
  mode: 'both',
  testset_size: 30,
  matching_rule: 'Span IoU >= 50%.',
  category_counts: {
    clear_requirements: 4,
    vague_wording: 4,
    contradictions: 5,
  },
  summary: {
    first_pass: {
      evidence_validity: { valid: 131, total: 131, dropped: 0, rate: 1.0 },
      ambiguity_recall: { matched: 52, total: 59, rate: 0.8814 },
      false_flag_rate: { false_flags: 13, total_returned_unclear: 66, rate: 0.197 },
      conflict_recall: { matched: 9, total: 10, rate: 0.9 },
      pending_dependency_recall: { matched: 11, total: 12, rate: 0.9167 },
      confirmed_leakage: { leaked: 0, total_must_not_confirm: 76, rate: 0.0 },
      question_checks: {
        open_items_linked: { linked: 202, total: 202, rate: 1.0 },
        single_decision_per_question: { passed: 190, total: 190, rate: 1.0 },
        no_template_wording: { passed: 190, total: 190, rate: 1.0 },
        dense_priorities: { passed: 30, total: 30, rate: 1.0 },
        contradictions_first: { passed: 9, total: 9, rate: 1.0 },
      },
      verification_effect: {
        gaps_matched_expected: 0,
        gaps_total: 0,
        gap_match_rate: 0.0,
        weak_verdicts_truly_unsupported: 0,
        weak_verdicts_total: 0,
        weak_precision_rate: 0.0,
      },
    },
    verified: {
      evidence_validity: { valid: 132, total: 132, dropped: 0, rate: 1.0 },
      ambiguity_recall: { matched: 55, total: 59, rate: 0.9322 },
      false_flag_rate: { false_flags: 9, total_returned_unclear: 65, rate: 0.1385 },
      conflict_recall: { matched: 9, total: 10, rate: 0.9 },
      pending_dependency_recall: { matched: 12, total: 12, rate: 1.0 },
      confirmed_leakage: { leaked: 0, total_must_not_confirm: 76, rate: 0.0 },
      question_checks: {
        open_items_linked: { linked: 202, total: 202, rate: 1.0 },
        single_decision_per_question: { passed: 190, total: 190, rate: 1.0 },
        no_template_wording: { passed: 190, total: 190, rate: 1.0 },
        dense_priorities: { passed: 30, total: 30, rate: 1.0 },
        contradictions_first: { passed: 8, total: 8, rate: 1.0 },
      },
      verification_effect: {
        gaps_matched_expected: 3,
        gaps_total: 4,
        gap_match_rate: 0.75,
        weak_verdicts_truly_unsupported: 2,
        weak_verdicts_total: 2,
        weak_precision_rate: 1.0,
      },
    },
  },
  before_after: {
    improvement_description: 'Fixed multi-word role promises and Hidden Scope search/booking patterns.',
    mode_compared: 'verified',
    before: {
      ambiguity_recall: { matched: 52, total: 59, rate: 0.8814 },
      false_flag_rate: { false_flags: 13, total_returned_unclear: 66, rate: 0.197 },
      conflict_recall: { matched: 9, total: 10, rate: 0.9 },
      pending_dependency_recall: { matched: 11, total: 12, rate: 0.9167 },
      confirmed_leakage: { leaked: 0, total_must_not_confirm: 76, rate: 0.0 },
    },
    after: {
      ambiguity_recall: { matched: 55, total: 59, rate: 0.9322 },
      false_flag_rate: { false_flags: 9, total_returned_unclear: 65, rate: 0.1385 },
      conflict_recall: { matched: 9, total: 10, rate: 0.9 },
      pending_dependency_recall: { matched: 12, total: 12, rate: 1.0 },
      confirmed_leakage: { leaked: 0, total_must_not_confirm: 76, rate: 0.0 },
    },
  },
  failures: [
    { request_id: 'BR-06', category: 'vague_wording', what_went_wrong: 'Missed expected Missing Metric: "fast"' },
  ],
  limitations:
    'Measured on a small hand-labelled test set of 30 requests reviewed by one reviewer. Results apply only to this test set.',
};

afterEach(() => {
  vi.restoreAllMocks();
  window.history.replaceState(null, '', '/');
});

describe('Second-Pass Verification UI', () => {
  it('displays summary verification counts, weak-support and possible-duplicate chips, and Add/Dismiss gap actions', () => {
    const verification = {
      status: 'completed',
      verdicts: [
        { item_id: 'C1', verdict: 'weak', reason: 'High-level deliverable needs concrete page list.' },
      ],
      overlaps: [{ item_ids: ['C1', 'C2'], reason: 'Both refer to the same website deliverable.' }],
      missed: [
        {
          id: 'G1',
          title: 'Urgent deadline without a date',
          evidence: 'ASAP',
          start: 10,
          end: 14,
          tag_or_missing: 'Missing Metric',
          reason: 'ASAP has no calendar deadline.',
          status: 'pending',
        },
        {
          id: 'G2',
          title: 'Website hosting',
          evidence: null,
          start: null,
          end: null,
          tag_or_missing: 'Missing Decision',
          reason: 'Hosting provider is unspecified.',
          status: 'pending',
        },
      ],
      supported_count: 12,
      weak_count: 1,
      unsupported_count: 0,
      gaps_count: 2,
    };

    const onGapAction = vi.fn();

    render(
      <>
        <AnalysisSummaryBar
          analysisMode="gemini"
          confirmedCount={2}
          approvedCount={0}
          unclearCount={1}
          contradictionCount={0}
          conflictCount={0}
          missingCount={1}
          droppedCount={0}
          questionsCount={2}
          verification={verification}
        />
        <AnalysisColumns
          activeTab="confirmed"
          onChangeTab={vi.fn()}
          confirmedItems={[
            { id: 'C1', requirement: 'Build a website', evidence_phrase: 'website', start: 0, end: 7, approved: false },
            { id: 'C2', requirement: 'New studio website', evidence_phrase: 'studio website', start: 0, end: 7, approved: false },
          ]}
          unclearItems={[]}
          conflictCount={0}
          missingItems={[]}
          questions={[]}
          verification={verification}
          selectedItemId={null}
          selectionSource={null}
          onSelectCard={vi.fn()}
          onToggleApproveConfirmed={vi.fn()}
          onApproveUnclearWithAnswer={vi.fn()}
          onApproveMissingWithAnswer={vi.fn()}
        />
        <VerificationGapsPanel verification={verification} onGapAction={onGapAction} />
      </>
    );

    expect(screen.getByTestId('summary-verification')).toHaveTextContent(
      'Verified: 12 supported, 1 weak, 2 gaps found'
    );
    expect(screen.getByTestId('verification-weak-C1')).toHaveTextContent('Verification: weak support');
    expect(screen.getByTestId('verification-overlap-C1')).toHaveTextContent('Possible duplicate');

    fireEvent.click(screen.getByTestId('verification-gap-add-G1'));
    expect(onGapAction).toHaveBeenCalledWith('G1', 'add');

    fireEvent.click(screen.getByTestId('verification-gap-dismiss-G2'));
    expect(onGapAction).toHaveBeenCalledWith('G2', 'dismiss');
  });

  it('shows Verification unavailable badge when second pass is skipped', () => {
    render(
      <AnalysisSummaryBar
        analysisMode="gemini"
        confirmedCount={1}
        approvedCount={0}
        unclearCount={0}
        contradictionCount={0}
        conflictCount={0}
        missingCount={0}
        droppedCount={0}
        questionsCount={0}
        verification={{ status: 'unavailable', reason: 'Verification unavailable' }}
      />
    );
    expect(screen.getByTestId('summary-verification-unavailable')).toHaveTextContent(
      'Verification unavailable'
    );
  });
});

describe('Public /quality Page (no login)', () => {
  it('renders /quality directly from fixture results without calling /api/auth/me', async () => {
    window.history.replaceState(null, '', '/quality');
    const qualitySpy = vi
      .spyOn(api, 'getPublicQualityReport')
      .mockResolvedValueOnce(MOCK_QUALITY_REPORT);
    const authSpy = vi.spyOn(api, 'getCurrentUser');

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId('quality-metrics-table')).toBeInTheDocument();
    });

    expect(qualitySpy).toHaveBeenCalledTimes(1);
    expect(authSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId('quality-model')).toHaveTextContent('gemini-3.5-flash-lite');
    expect(screen.getByTestId('quality-testset-size')).toHaveTextContent('30 reviewed requests');
    expect(screen.getByTestId('quality-before-after')).toHaveTextContent(
      'Fixed multi-word role promises'
    );
    expect(screen.getByTestId('quality-failures-table')).toHaveTextContent('BR-06');
    expect(screen.getByTestId('quality-limitations')).toHaveTextContent('hand-labelled test set');
  });

  it('renders Development vs Held-out comparison, P/R/F1, 3-pass comparison, and Insufficient Data guard', async () => {
    const dualReport = {
      ...MOCK_QUALITY_REPORT,
      dataset_type: 'development',
      dataset_version: 'dev-v1.0',
      prompt_version: 'v2.2',
      rules_version: 'v2.2',
      insufficient_evaluation_data: false,
      leakage_check: { leakage_detected: false, dev_count: 30, heldout_count: 24 },
      datasets: {
        development: {
          ...MOCK_QUALITY_REPORT,
          dataset_type: 'development',
          dataset_version: 'dev-v1.0',
          dataset_origin: 'hand_labelled_single_reviewer',
          review_status: 'reviewed',
          prompt_version: 'v2.2',
          rules_version: 'v2.2',
          insufficient_evaluation_data: false,
          summary: {
            first_pass: {
              ...MOCK_QUALITY_REPORT.summary.first_pass,
              confirmed_prf1: { tp: 40, fp: 5, fn: 4, precision: 0.8889, recall: 0.9091, f1: 0.8989, undefined_reason: null },
              unclear_prf1: { tp: 52, fp: 8, fn: 7, precision: 0.8667, recall: 0.8814, f1: 0.874, undefined_reason: null },
              missing_prf1: { tp: 60, fp: 10, fn: 5, precision: 0.8571, recall: 0.9231, f1: 0.8889, undefined_reason: null },
              ambiguity_prf1: { tp: 50, fp: 10, fn: 9, precision: 0.8333, recall: 0.8475, f1: 0.8403, undefined_reason: null },
              conflict_prf1: { tp: 9, fp: 0, fn: 1, precision: 1.0, recall: 0.9, f1: 0.9474, undefined_reason: null },
              pending_dependency_prf1: { tp: 11, fp: 0, fn: 1, precision: 1.0, recall: 0.9167, f1: 0.9565, undefined_reason: null },
              question_relevance: { relevant: 180, total: 190, rate: 0.9474 },
              duplicate_question_rate: { duplicates: 0, total: 190, rate: 0.0 },
              unsupported_finding_rate: { unsupported: 0, total: 131, rate: 0.0 },
            },
            verified: {
              ...MOCK_QUALITY_REPORT.summary.verified,
              confirmed_prf1: { tp: 40, fp: 5, fn: 4, precision: 0.8889, recall: 0.9091, f1: 0.8989, undefined_reason: null },
              unclear_prf1: { tp: 55, fp: 7, fn: 4, precision: 0.8871, recall: 0.9322, f1: 0.9091, undefined_reason: null },
              missing_prf1: { tp: 60, fp: 10, fn: 5, precision: 0.8571, recall: 0.9231, f1: 0.8889, undefined_reason: null },
              ambiguity_prf1: { tp: 53, fp: 9, fn: 6, precision: 0.8548, recall: 0.8983, f1: 0.876, undefined_reason: null },
              conflict_prf1: { tp: 9, fp: 0, fn: 1, precision: 1.0, recall: 0.9, f1: 0.9474, undefined_reason: null },
              pending_dependency_prf1: { tp: 12, fp: 0, fn: 0, precision: 1.0, recall: 1.0, f1: 1.0, undefined_reason: null },
              question_relevance: { relevant: 182, total: 190, rate: 0.9579 },
              duplicate_question_rate: { duplicates: 0, total: 190, rate: 0.0 },
              unsupported_finding_rate: { unsupported: 0, total: 132, rate: 0.0 },
            },
          },
          pass_comparison: {
            second_pass_auditor: {
              correctly_detected_issues: 3,
              newly_detected_issues: 3,
              incorrectly_flagged_issues: 1,
              correctly_rejected_unsupported_findings: 2,
              issues_missed_by_both_passes: 4,
              verification_introduced_errors: 1,
              verdict_note: 'Verification improved unclear F1 by +0.0351.',
            },
          },
          fp_fn_breakdown: {
            total_false_positives: 7,
            total_false_negatives: 4,
            false_positives_by_category: { unclear: 7 },
            false_negatives_by_category: { unclear: 4 },
          },
          per_category: {
            vague_wording: {
              count: 4,
              confirmed_prf1: { f1: 1.0 },
              unclear_prf1: { f1: 0.9 },
              missing_prf1: { f1: 0.85 },
              confirmed_leakage: 0,
              failure_count: 1,
            },
          },
        },
        held_out: {
          ...MOCK_QUALITY_REPORT,
          testset_size: 24,
          dataset_type: 'held_out',
          dataset_version: 'heldout-v1.0',
          dataset_origin: 'synthetic_awaiting_human_review',
          review_status: 'awaiting_human_review',
          prompt_version: 'v2.2',
          rules_version: 'v2.2',
          insufficient_evaluation_data: false,
          summary: {
            first_pass: {
              ...MOCK_QUALITY_REPORT.summary.first_pass,
              confirmed_prf1: { tp: 30, fp: 4, fn: 3, precision: 0.8824, recall: 0.9091, f1: 0.8955, undefined_reason: null },
              unclear_prf1: { tp: 35, fp: 5, fn: 4, precision: 0.875, recall: 0.8974, f1: 0.8861, undefined_reason: null },
              missing_prf1: { tp: 40, fp: 8, fn: 4, precision: 0.8333, recall: 0.9091, f1: 0.8696, undefined_reason: null },
              ambiguity_prf1: { tp: 34, fp: 6, fn: 5, precision: 0.85, recall: 0.8718, f1: 0.8608, undefined_reason: null },
              conflict_prf1: { tp: 5, fp: 0, fn: 0, precision: 1.0, recall: 1.0, f1: 1.0, undefined_reason: null },
              pending_dependency_prf1: { tp: 7, fp: 0, fn: 0, precision: 1.0, recall: 1.0, f1: 1.0, undefined_reason: null },
              question_relevance: { relevant: 110, total: 120, rate: 0.9167 },
              duplicate_question_rate: { duplicates: 0, total: 120, rate: 0.0 },
              unsupported_finding_rate: { unsupported: 0, total: 90, rate: 0.0 },
            },
            verified: {
              ...MOCK_QUALITY_REPORT.summary.verified,
              confirmed_prf1: { tp: 30, fp: 4, fn: 3, precision: 0.8824, recall: 0.9091, f1: 0.8955, undefined_reason: null },
              unclear_prf1: { tp: 36, fp: 5, fn: 3, precision: 0.878, recall: 0.9231, f1: 0.9, undefined_reason: null },
              missing_prf1: { tp: 40, fp: 8, fn: 4, precision: 0.8333, recall: 0.9091, f1: 0.8696, undefined_reason: null },
              ambiguity_prf1: { tp: 35, fp: 6, fn: 4, precision: 0.8537, recall: 0.8974, f1: 0.875, undefined_reason: null },
              conflict_prf1: { tp: 5, fp: 0, fn: 0, precision: 1.0, recall: 1.0, f1: 1.0, undefined_reason: null },
              pending_dependency_prf1: { tp: 7, fp: 0, fn: 0, precision: 1.0, recall: 1.0, f1: 1.0, undefined_reason: null },
              question_relevance: { relevant: 112, total: 120, rate: 0.9333 },
              duplicate_question_rate: { duplicates: 0, total: 120, rate: 0.0 },
              unsupported_finding_rate: { unsupported: 0, total: 91, rate: 0.0 },
            },
          },
          pass_comparison: {
            second_pass_auditor: {
              correctly_detected_issues: 1,
              newly_detected_issues: 1,
              incorrectly_flagged_issues: 0,
              correctly_rejected_unsupported_findings: 0,
              issues_missed_by_both_passes: 3,
              verification_introduced_errors: 0,
              verdict_note: 'Verification improved unclear F1 by +0.0139.',
            },
          },
          fp_fn_breakdown: {
            total_false_positives: 5,
            total_false_negatives: 3,
            false_positives_by_category: { unclear: 5 },
            false_negatives_by_category: { unclear: 3 },
          },
          per_category: {},
        },
      },
    };

    vi.spyOn(api, 'getPublicQualityReport').mockResolvedValueOnce(dualReport);
    const { unmount } = render(<QualityPage theme="light" onToggleTheme={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByTestId('quality-dev-vs-heldout')).toBeInTheDocument();
    });
    expect(screen.getByTestId('quality-prf1-table')).toBeInTheDocument();
    expect(screen.getByTestId('quality-pass-comparison')).toBeInTheDocument();
    expect(screen.getByTestId('quality-fp-fn')).toBeInTheDocument();
    expect(screen.getByTestId('quality-per-category')).toBeInTheDocument();

    // Switch to Held-out tab and confirm honest synthetic review badge
    fireEvent.click(screen.getByTestId('quality-tab-heldout'));
    expect(screen.getByTestId('quality-review-badge')).toHaveTextContent(
      'Synthetic — Awaiting Human Review'
    );
    unmount();

    // Insufficient data guard hides misleading metric tables
    vi.spyOn(api, 'getPublicQualityReport').mockResolvedValueOnce({
      ...MOCK_QUALITY_REPORT,
      testset_size: 3,
      dataset_type: 'held_out',
      insufficient_evaluation_data: true,
      min_independent_samples: 15,
    });
    render(<QualityPage theme="light" onToggleTheme={vi.fn()} />);
    await waitFor(() => {
      expect(screen.getByTestId('quality-insufficient-data')).toHaveTextContent(
        'Insufficient evaluation data'
      );
    });
    expect(screen.queryByTestId('quality-metrics-table')).not.toBeInTheDocument();
  });
});
