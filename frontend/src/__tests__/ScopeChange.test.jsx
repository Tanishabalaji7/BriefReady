import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ScopeChangePanel } from '../components/ScopeChangePanel';
import { VersionHistoryDrawer } from '../components/VersionHistoryDrawer';
import * as api from '../services/api';

const SAMPLE_MSG =
  "Hi! Can we also add a blog section with categories? Let's move the launch date to 30 January so we have extra time to review. Actually, we need to keep the total budget under ₹35,000.";

const MOCK_COMPARISON = {
  id: 'comp-1',
  analysis_id: 'hist-1',
  message_text: SAMPLE_MSG,
  created_at: '2026-12-26T12:00:00Z',
  status: 'pending',
  decisions_applied: {},
  result: {
    new: [
      {
        id: 'SN1',
        title: 'Add blog section with categories',
        evidence: 'also add a blog section with categories',
        start: 11,
        end: 50,
        explanation: 'Introduces a blog feature outside current scope.',
        suggested_tag: 'Hidden Scope Multiplier',
      },
    ],
    changed: [
      {
        id: 'SG1',
        item_id: 'C2',
        related_requirement: 'Site must go live by 20 January',
        evidence: "Let's move the launch date to 30 January so we have extra time to review",
        start: 52,
        end: 124,
        explanation: 'Client proposed moving launch date to 30 January.',
        proposed_wording: 'Site must go live by 30 January',
      },
    ],
    conflicts: [
      {
        id: 'SC1',
        item_id: 'C1',
        related_requirement: 'Project budget of ₹50,000',
        evidence: 'Actually, we need to keep the total budget under ₹35,000',
        start: 126,
        end: 182,
        explanation: 'Conflicts with approved ₹50,000 budget.',
      },
    ],
    dropped_count: 0,
    analysis_mode: 'fallback',
    fallback_reason: 'Rule-based fallback used in test.',
    summary: '1 new, 1 changed, 1 conflict',
  },
};

describe('ScopeChangePanel', () => {
  it('loads sample change message in one click, renders 3 groups with highlights, and applies explicit decisions', async () => {
    const onCompare = vi.fn().mockResolvedValue(MOCK_COMPARISON);
    const onApplyDecisions = vi.fn().mockResolvedValue(true);

    render(
      <ScopeChangePanel
        comparisons={[MOCK_COMPARISON]}
        sampleChangeMessage={SAMPLE_MSG}
        onCompare={onCompare}
        onApplyDecisions={onApplyDecisions}
      />
    );

    // One-click sample loader fills textarea
    fireEvent.click(screen.getByTestId('load-sample-change-btn'));
    expect(screen.getByTestId('scope-message-textarea')).toHaveValue(SAMPLE_MSG);

    // Summary line & fallback banner
    expect(screen.getByTestId('scope-summary-line')).toHaveTextContent('1 new, 1 changed, 1 conflict');
    expect(screen.getByTestId('scope-fallback-banner')).toBeInTheDocument();

    // Highlighted spans rendered via index offsets (not replaced text)
    expect(screen.getByTestId('scope-highlight-SN1')).toBeInTheDocument();
    expect(screen.getByTestId('scope-highlight-SG1')).toBeInTheDocument();
    expect(screen.getByTestId('scope-highlight-SC1')).toBeInTheDocument();

    // Apply button disabled until user picks explicit decisions
    const applyBtn = screen.getByTestId('scope-apply-decisions-btn');
    expect(applyBtn).toBeDisabled();

    fireEvent.click(screen.getByTestId('decision-accept_new-SN1'));
    fireEvent.click(screen.getByTestId('decision-accept_change-SG1'));
    fireEvent.click(screen.getByTestId('decision-mark_conflict-SC1'));

    // Per-result "Decided" chips appear immediately
    expect(screen.getByTestId('scope-decided-SN1')).toHaveTextContent('Decided:');
    expect(screen.getByTestId('scope-decided-SG1')).toHaveTextContent('Decided:');
    expect(screen.getByTestId('scope-decided-SC1')).toHaveTextContent('Decided:');

    // Clicking Apply Decisions opens confirmation summary showing what will change
    expect(applyBtn).not.toBeDisabled();
    fireEvent.click(applyBtn);

    expect(screen.getByTestId('scope-apply-confirm-box')).toBeInTheDocument();
    expect(screen.getByTestId('scope-apply-confirm-box')).toHaveTextContent('Needs re-approval');
    expect(screen.getByTestId('scope-apply-confirm-box')).toHaveTextContent('Contradiction item');
    expect(onApplyDecisions).not.toHaveBeenCalled();

    // Confirming applies the selected decisions
    fireEvent.click(screen.getByTestId('scope-confirm-apply-btn'));

    await waitFor(() => {
      expect(onApplyDecisions).toHaveBeenCalledWith('comp-1', [
        { result_id: 'SN1', decision: 'accept_new' },
        { result_id: 'SG1', decision: 'accept_change' },
        { result_id: 'SC1', decision: 'mark_conflict' },
      ]);
    });
  });

  it('shows clear empty state when comparison returns no changes', () => {
    render(
      <ScopeChangePanel
        comparisons={[
          {
            id: 'comp-empty',
            analysis_id: 'hist-1',
            message_text: 'Thanks, talk tomorrow!',
            created_at: '2026-12-26T12:00:00Z',
            status: 'dismissed',
            decisions_applied: {},
            result: {
              new: [],
              changed: [],
              conflicts: [],
              dropped_count: 0,
              analysis_mode: 'gemini',
              fallback_reason: null,
              summary: 'No scope changes found.',
            },
          },
        ]}
        onCompare={vi.fn()}
        onApplyDecisions={vi.fn()}
      />
    );

    expect(screen.getByTestId('scope-no-changes')).toBeInTheDocument();
    expect(screen.getByTestId('scope-summary-line')).toHaveTextContent(
      'No scope changes found.'
    );
  });
});

describe('VersionHistoryDrawer', () => {
  it('renders immutable version timeline, read-only snapshot view, and Compare with previous diff', async () => {
    vi.spyOn(api, 'getAnalysisVersion').mockResolvedValueOnce({
      id: 'v2',
      analysis_id: 'hist-1',
      version_no: 2,
      created_at: '2026-12-26T12:05:00Z',
      label: 'Approvals updated (2 approved)',
      source: 'approval',
      confirmed_count: 2,
      approved_count: 2,
      unclear_count: 0,
      missing_count: 0,
      snapshot_json: {
        confirmed_items: [
          { id: 'C1', requirement: 'Project budget of ₹50,000', approved: true },
        ],
        unclear_items: [],
        missing_items: [],
      },
    });

    vi.spyOn(api, 'diffAnalysisVersions').mockResolvedValueOnce({
      analysis_id: 'hist-1',
      from_version: 1,
      to_version: 2,
      added: [],
      removed: [],
      changed: [
        {
          id: 'C1',
          category: 'confirmed',
          change_type: 'changed',
          label: 'Project budget of ₹50,000',
          details: 'Approved',
        },
      ],
    });

    render(
      <VersionHistoryDrawer
        isOpen={true}
        onClose={vi.fn()}
        analysisId="hist-1"
        versions={[
          {
            id: 'v2',
            analysis_id: 'hist-1',
            version_no: 2,
            created_at: '2026-12-26T12:05:00Z',
            label: 'Approvals updated (2 approved)',
            source: 'approval',
            confirmed_count: 2,
            approved_count: 2,
            unclear_count: 0,
            missing_count: 0,
          },
          {
            id: 'v1',
            analysis_id: 'hist-1',
            version_no: 1,
            created_at: '2026-12-26T12:00:00Z',
            label: 'Initial analysis',
            source: 'initial',
            confirmed_count: 2,
            approved_count: 0,
            unclear_count: 0,
            missing_count: 0,
          },
        ]}
      />
    );

    expect(screen.getByTestId('version-item-2')).toBeInTheDocument();
    expect(screen.getByTestId('version-item-1')).toBeInTheDocument();

    // View read-only snapshot v2
    fireEvent.click(screen.getByTestId('version-view-2'));
    await waitFor(() => {
      expect(screen.getByTestId('version-snapshot-view')).toBeInTheDocument();
    });
    expect(screen.getByText('Project budget of ₹50,000')).toBeInTheDocument();

    // Compare v2 with previous (v1)
    fireEvent.click(screen.getByTestId('version-diff-2'));
    await waitFor(() => {
      expect(screen.getByTestId('version-diff-view')).toBeInTheDocument();
    });
    expect(screen.getByTestId('diff-changed')).toHaveTextContent('Approved');
  });
});
