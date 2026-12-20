import React, { useMemo, useState } from 'react';
import { TopNav } from './components/TopNav';
import { InputStage } from './components/InputStage';
import { AnalysisSummaryBar } from './components/AnalysisSummaryBar';
import { OriginalRequestPane } from './components/OriginalRequestPane';
import { AnalysisColumns } from './components/AnalysisColumns';
import { QuestionsPanel } from './components/QuestionsPanel';
import { BriefEditorPanel } from './components/BriefEditorPanel';
import { useTheme } from './hooks/useTheme';
import { analyzeClientRequest } from './services/api';

export default function App() {
  const { theme, toggleTheme } = useTheme();

  // Input & API state
  const [rawText, setRawText] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [validationError, setValidationError] = useState('');
  const [apiError, setApiError] = useState('');

  // Active session analysis state (preserved strictly in memory during session)
  const [analysis, setAnalysis] = useState(null);
  const [confirmedItems, setConfirmedItems] = useState([]);
  const [unclearItems, setUnclearItems] = useState([]);
  const [missingItems, setMissingItems] = useState([]);
  const [questions, setQuestions] = useState([]);

  // Two-way highlight/card tracing & active category tab state
  const [activeTab, setActiveTab] = useState('confirmed'); // 'confirmed' | 'unclear' | 'missing'
  const [selectedItemId, setSelectedItemId] = useState(null);
  const [selectionSource, setSelectionSource] = useState(null); // 'card' | 'highlight'

  // Editable Brief state
  const [projectTitle, setProjectTitle] = useState('Client Project Brief');
  const [summaryNotes, setSummaryNotes] = useState('');
  const [deliverables, setDeliverables] = useState([]);

  const handleChangeText = (value) => {
    setRawText(value);
    if (validationError && value.trim()) {
      setValidationError('');
    }
  };

  const handleAnalyze = async () => {
    if (!rawText.trim()) {
      setValidationError('Please paste a client request or conversation before analyzing.');
      return;
    }

    setValidationError('');
    setApiError('');
    setIsLoading(true);

    try {
      const data = await analyzeClientRequest(rawText);
      const originalConfirmed = (data.confirmed || []).map((item) => ({
        ...item,
        approved: false,
        source_type: 'original',
      }));

      setAnalysis({
        originalText: data.original_text ?? rawText,
        droppedCount: data.dropped_count ?? 0,
        analysisMode: data.analysis_mode || 'fallback',
        fallbackReason: data.fallback_reason || null,
      });
      const nextUnclear = data.unclear || [];
      const nextMissing = data.missing || [];

      setConfirmedItems(originalConfirmed);
      setUnclearItems(nextUnclear);
      setMissingItems(nextMissing);
      setQuestions(data.questions || []);
      // Default to Confirmed unless there are no Confirmed items and Unclear has items
      setActiveTab(
        originalConfirmed.length > 0 || nextUnclear.length === 0 ? 'confirmed' : 'unclear'
      );
      setSelectedItemId(null);
      setSelectionSource(null);
      setProjectTitle('Client Project Brief');
      setSummaryNotes('');
      setDeliverables([]);
    } catch (err) {
      setApiError(
        err?.message || 'Analysis failed unexpectedly. Please check your connection and retry.'
      );
    } finally {
      setIsLoading(false);
    }
  };

  const handleReset = () => {
    setAnalysis(null);
    setConfirmedItems([]);
    setUnclearItems([]);
    setMissingItems([]);
    setQuestions([]);
    setActiveTab('confirmed');
    setSelectedItemId(null);
    setSelectionSource(null);
    setValidationError('');
    setApiError('');
    setDeliverables([]);
    setSummaryNotes('');
    setProjectTitle('Client Project Brief');
  };

  const handleSelectCard = (itemId) => {
    setSelectedItemId(itemId);
    setSelectionSource('card');
  };

  const handleSelectHighlight = (itemId) => {
    if (confirmedItems.some((item) => item.id === itemId)) {
      setActiveTab('confirmed');
    } else if (unclearItems.some((item) => item.id === itemId)) {
      setActiveTab('unclear');
    } else if (missingItems.some((item) => item.id === itemId)) {
      setActiveTab('missing');
    }
    setSelectedItemId(itemId);
    setSelectionSource('highlight');
  };

  const handleToggleApproveConfirmed = (itemId) => {
    setConfirmedItems((prev) =>
      prev.map((item) =>
        item.id === itemId ? { ...item, approved: !item.approved } : item
      )
    );
  };

  const handleEditApprovedRequirement = (itemId, updatedText) => {
    setConfirmedItems((prev) =>
      prev.map((item) =>
        item.id === itemId ? { ...item, requirement: updatedText } : item
      )
    );
  };

  const handleApproveUnclearWithAnswer = (unclearItem, clientAnswer) => {
    const newId = `C${confirmedItems.length + 1}`;
    const promoted = {
      id: newId,
      requirement: `${unclearItem.requirement} — ${clientAnswer}`,
      evidence_phrase: unclearItem.evidence_phrase,
      start: unclearItem.start,
      end: unclearItem.end,
      approved: true,
      source_type: 'clarification_unclear',
      client_answer: clientAnswer,
    };

    setUnclearItems((prev) => prev.filter((item) => item.id !== unclearItem.id));
    setConfirmedItems((prev) => [...prev, promoted]);
    setQuestions((prev) => prev.filter((q) => q.related_item_id !== unclearItem.id));
    setSelectedItemId(newId);
    setSelectionSource('card');
  };

  const handleApproveMissingWithAnswer = (missingItem, clientAnswer) => {
    const newId = `C${confirmedItems.length + 1}`;
    const promoted = {
      id: newId,
      requirement: `${missingItem.decision}: ${clientAnswer}`,
      evidence_phrase: null,
      start: null,
      end: null,
      approved: true,
      source_type: 'clarification_missing',
      original_question: missingItem.decision,
      client_answer: clientAnswer,
    };

    setMissingItems((prev) => prev.filter((item) => item.id !== missingItem.id));
    setConfirmedItems((prev) => [...prev, promoted]);
    setQuestions((prev) => prev.filter((q) => q.related_item_id !== missingItem.id));
    setSelectedItemId(newId);
    setSelectionSource(null);
  };

  const approvedCount = useMemo(
    () => confirmedItems.filter((item) => item.approved).length,
    [confirmedItems]
  );

  const contradictionCount = useMemo(
    () => unclearItems.filter((item) => item.ambiguity_tag === 'Contradiction').length,
    [unclearItems]
  );

  return (
    <div className="app-shell">
      <TopNav
        theme={theme}
        onToggleTheme={toggleTheme}
        hasAnalysis={Boolean(analysis)}
        analysisMode={analysis?.analysisMode}
        onReset={handleReset}
      />

      <main className="main-content">
        {!analysis ? (
          <InputStage
            rawText={rawText}
            onChangeText={handleChangeText}
            onAnalyze={handleAnalyze}
            isLoading={isLoading}
            validationError={validationError}
            apiError={apiError}
            onRetry={handleAnalyze}
          />
        ) : (
          <>
            <AnalysisSummaryBar
              analysisMode={analysis.analysisMode}
              fallbackReason={analysis.fallbackReason}
              confirmedCount={confirmedItems.length}
              approvedCount={approvedCount}
              unclearCount={unclearItems.length}
              contradictionCount={contradictionCount}
              missingCount={missingItems.length}
              droppedCount={analysis.droppedCount}
              questionsCount={questions.length}
            />

            <div className="split-workspace">
              <OriginalRequestPane
                originalText={analysis.originalText}
                confirmedItems={confirmedItems}
                unclearItems={unclearItems}
                selectedItemId={selectedItemId}
                selectionSource={selectionSource}
                onSelectHighlight={handleSelectHighlight}
              />

              <AnalysisColumns
                activeTab={activeTab}
                onChangeTab={setActiveTab}
                confirmedItems={confirmedItems}
                unclearItems={unclearItems}
                missingItems={missingItems}
                questions={questions}
                selectedItemId={selectedItemId}
                selectionSource={selectionSource}
                onSelectCard={handleSelectCard}
                onToggleApproveConfirmed={handleToggleApproveConfirmed}
                onApproveUnclearWithAnswer={handleApproveUnclearWithAnswer}
                onApproveMissingWithAnswer={handleApproveMissingWithAnswer}
              />
            </div>

            <QuestionsPanel
              questions={questions}
              unclearItems={unclearItems}
              missingItems={missingItems}
              onSelectRelatedItem={handleSelectHighlight}
            />

            <BriefEditorPanel
              originalText={analysis.originalText}
              analysisMode={analysis.analysisMode}
              confirmedItems={confirmedItems}
              unclearItems={unclearItems}
              missingItems={missingItems}
              questions={questions}
              projectTitle={projectTitle}
              onChangeProjectTitle={setProjectTitle}
              summaryNotes={summaryNotes}
              onChangeSummaryNotes={setSummaryNotes}
              deliverables={deliverables}
              onChangeDeliverables={setDeliverables}
              onEditApprovedRequirement={handleEditApprovedRequirement}
            />
          </>
        )}
      </main>
    </div>
  );
}

