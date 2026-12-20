/**
 * Formatting helpers for client-ready Clarification Questions and Project Brief copy output.
 */

export function formatQuestionsForClient(questions = []) {
  if (!questions.length) {
    return 'No open clarification questions remain.';
  }

  const sorted = [...questions].sort((a, b) => {
    const aContra = a.category?.toLowerCase() === 'contradiction' ? 0 : 1;
    const bContra = b.category?.toLowerCase() === 'contradiction' ? 0 : 1;
    if (aContra !== bContra) return aContra - bContra;
    return (a.priority ?? 3) - (b.priority ?? 3);
  });

  const lines = [
    'Hi,',
    '',
    'Before we finalize the project scope, could you please clarify the following points?',
    '',
  ];

  sorted.forEach((q, idx) => {
    const tag = q.category ? `[${q.category}] ` : '';
    lines.push(`${idx + 1}. ${tag}${q.question}`);
    if (q.reason) {
      lines.push(`   Why this matters: ${q.reason}`);
    }
  });

  lines.push('');
  lines.push('Once confirmed, I will update the project brief accordingly.');
  return lines.join('\n');
}

export function formatBriefAsText({
  projectTitle,
  summaryNotes,
  originalRequest,
  approvedRequirements,
  deliverables,
  unresolvedItems,
  missingDecisions,
  questions,
}) {
  const lines = [];
  lines.push(`# ${projectTitle || 'Project Brief'}`);
  lines.push('Generated with BriefReady (Working scoping document — not a legal contract)');
  lines.push('');

  if (summaryNotes && summaryNotes.trim()) {
    lines.push('## Project Overview & Notes');
    lines.push(summaryNotes.trim());
    lines.push('');
  }

  lines.push('## 1. Approved Confirmed Requirements');
  if (!approvedRequirements.length) {
    lines.push('- No requirements have been explicitly approved yet.');
  } else {
    approvedRequirements.forEach((item) => {
      lines.push(`- [${item.id}] ${item.requirement}`);
      if (item.source_type === 'original' && item.evidence_phrase) {
        lines.push(`  • Original request evidence: "${item.evidence_phrase}"`);
      } else if (item.source_type === 'clarification_unclear') {
        if (item.evidence_phrase) {
          lines.push(`  • Original ambiguous wording: "${item.evidence_phrase}"`);
        }
        if (item.client_answer) {
          lines.push(`  • Approved client clarification: ${item.client_answer}`);
        }
      } else if (item.source_type === 'clarification_missing') {
        lines.push('  • Source: Approved client clarification (not present in original request)');
        if (item.client_answer) {
          lines.push(`  • Client clarification: ${item.client_answer}`);
        }
      }
    });
  }
  lines.push('');

  lines.push('## 2. Deliverables Checklist');
  if (!deliverables.length) {
    lines.push('- [ ] Deliverables to be finalized after requirement approval');
  } else {
    deliverables.forEach((d) => {
      lines.push(`- [${d.completed ? 'x' : ' '}] ${d.text}`);
    });
  }
  lines.push('');

  lines.push('## 3. Unresolved Requirements (To be confirmed)');
  if (!unresolvedItems.length) {
    lines.push('- None — all ambiguities resolved.');
  } else {
    unresolvedItems.forEach((item) => {
      lines.push(
        `- [${item.id} | ${item.ambiguity_tag} | To be confirmed] ${item.requirement}`
      );
      if (item.evidence_phrase) {
        lines.push(`  • Original wording: "${item.evidence_phrase}"`);
      }
      lines.push(`  • Explanation: ${item.explanation}`);
    });
  }
  lines.push('');

  lines.push('## 4. Missing Decisions (To be confirmed)');
  if (!missingDecisions.length) {
    lines.push('- No open missing decisions.');
  } else {
    missingDecisions.forEach((item) => {
      lines.push(`- [${item.id} | To be confirmed] ${item.decision} — ${item.why_it_matters}`);
    });
  }
  lines.push('');

  lines.push('## 5. Questions Requiring Client Clarification');
  if (!questions.length) {
    lines.push('- No open clarification questions.');
  } else {
    questions.forEach((q, idx) => {
      lines.push(`${idx + 1}. [P${q.priority} | ${q.category}] ${q.question}`);
    });
  }
  lines.push('');

  lines.push('## 6. Original Client Request (Verbatim)');
  lines.push(originalRequest || '');

  return lines.join('\n');
}

