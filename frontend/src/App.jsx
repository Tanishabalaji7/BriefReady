import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { TopNav } from './components/TopNav';
import { LoginScreen } from './components/LoginScreen';
import { HistorySidebar } from './components/HistorySidebar';
import { InputStage } from './components/InputStage';
import { AnalysisSummaryBar } from './components/AnalysisSummaryBar';
import { OriginalRequestPane } from './components/OriginalRequestPane';
import { AnalysisColumns } from './components/AnalysisColumns';
import { QuestionsPanel } from './components/QuestionsPanel';
import { BriefEditorPanel } from './components/BriefEditorPanel';
import { useTheme } from './hooks/useTheme';
import {
  analyzeClientRequest,
  getCurrentUser,
  getHistoryItem,
  logoutUser,
  saveHistoryAnalysis,
  updateHistoryItem,
} from './services/api';
import { verifyReloadedItems } from './utils/evidenceCheck';

const SAVE_HISTORY_KEY = 'briefready_save_history';

function clearUrlHash() {
  if (typeof window !== 'undefined' && window.location && window.location.hash) {
    window.history.replaceState(
      null,
      '',
      window.location.pathname + window.location.search
    );
  }
}

function deriveHistoryStatus(confirmed, unclear, missing) {
  const hasApproved = confirmed.some((item) => item.approved);
  return hasApproved && unclear.length === 0 && missing.length === 0
    ? 'approved'
    : 'in_review';
}

export default function App() {
  const { theme, toggleTheme } = useTheme();

  // Authentication state ('loading' | 'authenticated' | 'unauthenticated' | 'guest')
  const [authStatus, setAuthStatus] = useState('loading');
  const [user, setUser] = useState(null);

  // Collapsible left sidebar state (desktop collapse + mobile slide-in drawer)
  const [isSidebarCollapsed, setIsSidebarCollapsed] = useState(false);
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = useState(false);

  // Input & API state
  const [rawText, setRawText] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [validationError, setValidationError] = useState('');
  const [apiError, setApiError] = useState('');

  // Active session analysis state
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

  // Analysis History state
  const [activeHistoryId, setActiveHistoryId] = useState(null);
  const [pendingDuplicate, setPendingDuplicate] = useState(null);
  const [historyRefreshKey, setHistoryRefreshKey] = useState(0);
  const [saveHistoryEnabled, setSaveHistoryEnabled] = useState(() => {
    try {
      const saved = window.localStorage.getItem(SAVE_HISTORY_KEY);
      if (saved === 'false') return false;
    } catch {
      // localStorage unavailable
    }
    return true;
  });

  const skipBriefAutoSyncRef = useRef(false);

  // Check session on initial load
  useEffect(() => {
    let cancelled = false;
    const checkAuth = async () => {
      try {
        const currentUser = await getCurrentUser();
        if (!cancelled) {
          if (currentUser) {
            setUser(currentUser);
            setAuthStatus('authenticated');
          } else {
            setUser(null);
            setAuthStatus('unauthenticated');
          }
        }
      } catch {
        if (!cancelled) {
          setUser(null);
          setAuthStatus('unauthenticated');
        }
      }
    };
    checkAuth();
    return () => {
      cancelled = true;
    };
  }, []);

  // Clear any stale URL hash (e.g. #clarification-questions) when on the empty start screen
  useEffect(() => {
    if (!analysis && authStatus !== 'loading') {
      clearUrlHash();
    }
  }, [analysis, authStatus]);

  const canSaveHistory = Boolean(user) && saveHistoryEnabled;

  const handleToggleSaveHistory = (enabled) => {
    setSaveHistoryEnabled(enabled);
    try {
      window.localStorage.setItem(SAVE_HISTORY_KEY, String(enabled));
    } catch {
      // ignore storage errors
    }
  };

  const handleAuthenticated = (authenticatedUser) => {
    clearUrlHash();
    setUser(authenticatedUser);
    setAuthStatus('authenticated');
    setHistoryRefreshKey((k) => k + 1);
  };

  const handleContinueWithoutSaving = () => {
    clearUrlHash();
    setUser(null);
    setAuthStatus('guest');
    setSaveHistoryEnabled(false);
    setActiveHistoryId(null);
    setPendingDuplicate(null);
  };

  const handleLogout = async () => {
    try {
      await logoutUser();
    } catch {
      // Clear local UI state regardless
    }
    setUser(null);
    setAuthStatus('unauthenticated');
    setIsMobileSidebarOpen(false);
    handleReset();
  };

  const handleToggleSidebar = () => {
    if (typeof window !== 'undefined' && window.innerWidth <= 960) {
      setIsMobileSidebarOpen((prev) => !prev);
    } else {
      setIsSidebarCollapsed((prev) => !prev);
    }
  };

  const persistHistoryUpdate = async (
    historyId,
    nextConfirmed,
    nextUnclear,
    nextMissing,
    nextQuestions,
    nextTitle = projectTitle,
    nextNotes = summaryNotes,
    nextDeliverables = deliverables
  ) => {
    if (!canSaveHistory || !historyId) return;
    try {
      await updateHistoryItem(historyId, {
        approvals_json: {
          confirmed_items: nextConfirmed,
          unclear_items: nextUnclear,
          missing_items: nextMissing,
          questions: nextQuestions,
          project_title: nextTitle,
          summary_notes: nextNotes,
          deliverables: nextDeliverables,
        },
        status: deriveHistoryStatus(nextConfirmed, nextUnclear, nextMissing),
      });
      setHistoryRefreshKey((k) => k + 1);
    } catch {
      // Non-blocking persistence error; active UI state remains intact
    }
  };

  // Debounced auto-save when the user edits brief fields (title, notes, deliverables)
  useEffect(() => {
    if (!canSaveHistory || !activeHistoryId || !analysis) return;
    if (skipBriefAutoSyncRef.current) {
      skipBriefAutoSyncRef.current = false;
      return;
    }

    const timer = setTimeout(() => {
      persistHistoryUpdate(
        activeHistoryId,
        confirmedItems,
        unclearItems,
        missingItems,
        questions,
        projectTitle,
        summaryNotes,
        deliverables
      );
    }, 350);

    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectTitle, summaryNotes, deliverables]);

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
      const nextUnclear = data.unclear || [];
      const nextMissing = data.missing || [];
      const nextQuestions = data.questions || [];
      const originalText = data.original_text ?? rawText;

      skipBriefAutoSyncRef.current = true;
      setAnalysis({
        originalText,
        droppedCount: data.dropped_count ?? 0,
        analysisMode: data.analysis_mode || 'fallback',
        fallbackReason: data.fallback_reason || null,
      });
      setConfirmedItems(originalConfirmed);
      setUnclearItems(nextUnclear);
      setMissingItems(nextMissing);
      setQuestions(nextQuestions);
      setActiveTab(
        originalConfirmed.length > 0 || nextUnclear.length === 0 ? 'confirmed' : 'unclear'
      );
      setSelectedItemId(null);
      setSelectionSource(null);
      setProjectTitle('Client Project Brief');
      setSummaryNotes('');
      setDeliverables([]);

      const initialApprovals = {
        confirmed_items: originalConfirmed,
        unclear_items: nextUnclear,
        missing_items: nextMissing,
        questions: nextQuestions,
        project_title: 'Client Project Brief',
        summary_notes: '',
        deliverables: [],
      };

      if (canSaveHistory) {
        try {
          if (pendingDuplicate?.id) {
            await updateHistoryItem(pendingDuplicate.id, {
              result_json: data,
              approvals_json: initialApprovals,
              status: 'in_review',
            });
            setActiveHistoryId(pendingDuplicate.id);
          } else {
            const saved = await saveHistoryAnalysis({
              original_text: originalText,
              result_json: data,
              approvals_json: initialApprovals,
              status: 'in_review',
            });
            setActiveHistoryId(saved.id);
          }
          setHistoryRefreshKey((k) => k + 1);
        } catch {
          // Do not block workspace display if history server save fails
        }
      } else {
        setActiveHistoryId(null);
      }
      setPendingDuplicate(null);
    } catch (err) {
      setApiError(
        err?.message || 'Analysis failed unexpectedly. Please check your connection and retry.'
      );
    } finally {
      setIsLoading(false);
    }
  };

  const handleReset = () => {
    clearUrlHash();
    setAnalysis(null);
    setRawText('');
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
    setActiveHistoryId(null);
    setPendingDuplicate(null);
  };

  const handleOpenHistoryItem = async (historyId) => {
    try {
      const record = await getHistoryItem(historyId);
      setIsMobileSidebarOpen(false);

      // Freshly duplicated record with no results yet -> load into input box and prompt user
      if (!record.result_json) {
        setAnalysis(null);
        setRawText(record.original_text || '');
        setConfirmedItems([]);
        setUnclearItems([]);
        setMissingItems([]);
        setQuestions([]);
        setActiveHistoryId(null);
        setPendingDuplicate({ id: record.id, title: record.title });
        setValidationError('');
        setApiError('');
        return;
      }

      const result = record.result_json;
      const approvals = record.approvals_json || {};
      const originalText = record.original_text;

      const rawConfirmed = Array.isArray(approvals.confirmed_items)
        ? approvals.confirmed_items
        : (result.confirmed || []).map((item) => ({
            ...item,
            approved: Boolean(item.approved),
            source_type: item.source_type || 'original',
          }));
      const rawUnclear = Array.isArray(approvals.unclear_items)
        ? approvals.unclear_items
        : result.unclear || [];
      const nextMissing = Array.isArray(approvals.missing_items)
        ? approvals.missing_items
        : result.missing || [];
      const nextQuestions = Array.isArray(approvals.questions)
        ? approvals.questions
        : result.questions || [];

      // Verify every saved evidence phrase still matches original_text on reload
      const verifiedConfirmed = verifyReloadedItems(originalText, rawConfirmed);
      const verifiedUnclear = verifyReloadedItems(originalText, rawUnclear);

      skipBriefAutoSyncRef.current = true;
      setRawText(originalText);
      setAnalysis({
        originalText,
        droppedCount: result.dropped_count ?? 0,
        analysisMode: result.analysis_mode || 'fallback',
        fallbackReason: result.fallback_reason || null,
      });
      setConfirmedItems(verifiedConfirmed);
      setUnclearItems(verifiedUnclear);
      setMissingItems(nextMissing);
      setQuestions(nextQuestions);
      setProjectTitle(approvals.project_title || record.title || 'Client Project Brief');
      setSummaryNotes(approvals.summary_notes || '');
      setDeliverables(Array.isArray(approvals.deliverables) ? approvals.deliverables : []);
      setActiveTab(
        verifiedConfirmed.length > 0 || verifiedUnclear.length === 0 ? 'confirmed' : 'unclear'
      );
      setSelectedItemId(null);
      setSelectionSource(null);
      setActiveHistoryId(record.id);
      setPendingDuplicate(null);
    } catch (err) {
      setApiError(err?.message || 'Unable to load the selected history item.');
      setIsMobileSidebarOpen(false);
    }
  };

  const handleDuplicatedItem = (createdCopy) => {
    setIsMobileSidebarOpen(false);
    setAnalysis(null);
    setRawText(createdCopy.original_text || '');
    setConfirmedItems([]);
    setUnclearItems([]);
    setMissingItems([]);
    setQuestions([]);
    setActiveHistoryId(null);
    setPendingDuplicate({ id: createdCopy.id, title: createdCopy.title });
    setValidationError('');
    setApiError('');
    setHistoryRefreshKey((k) => k + 1);
  };

  const handleDeletedHistoryId = (deletedId) => {
    if (activeHistoryId === deletedId) {
      setActiveHistoryId(null);
    }
    if (pendingDuplicate?.id === deletedId) {
      setPendingDuplicate(null);
    }
  };

  const handleClearedAllHistory = () => {
    setActiveHistoryId(null);
    setPendingDuplicate(null);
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
    const nextConfirmed = confirmedItems.map((item) =>
      item.id === itemId ? { ...item, approved: !item.approved } : item
    );
    setConfirmedItems(nextConfirmed);
    persistHistoryUpdate(
      activeHistoryId,
      nextConfirmed,
      unclearItems,
      missingItems,
      questions
    );
  };

  const handleEditApprovedRequirement = (itemId, updatedText) => {
    const nextConfirmed = confirmedItems.map((item) =>
      item.id === itemId ? { ...item, requirement: updatedText } : item
    );
    setConfirmedItems(nextConfirmed);
    persistHistoryUpdate(
      activeHistoryId,
      nextConfirmed,
      unclearItems,
      missingItems,
      questions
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

    const nextUnclear = unclearItems.filter((item) => item.id !== unclearItem.id);
    const nextConfirmed = [...confirmedItems, promoted];
    const nextQuestions = questions.filter((q) => q.related_item_id !== unclearItem.id);

    setUnclearItems(nextUnclear);
    setConfirmedItems(nextConfirmed);
    setQuestions(nextQuestions);
    setSelectedItemId(newId);
    setSelectionSource('card');
    persistHistoryUpdate(
      activeHistoryId,
      nextConfirmed,
      nextUnclear,
      missingItems,
      nextQuestions
    );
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

    const nextMissing = missingItems.filter((item) => item.id !== missingItem.id);
    const nextConfirmed = [...confirmedItems, promoted];
    const nextQuestions = questions.filter((q) => q.related_item_id !== missingItem.id);

    setMissingItems(nextMissing);
    setConfirmedItems(nextConfirmed);
    setQuestions(nextQuestions);
    setSelectedItemId(newId);
    setSelectionSource(null);
    persistHistoryUpdate(
      activeHistoryId,
      nextConfirmed,
      unclearItems,
      nextMissing,
      nextQuestions
    );
  };

  const approvedCount = useMemo(
    () => confirmedItems.filter((item) => item.approved).length,
    [confirmedItems]
  );

  const contradictionItems = useMemo(
    () => unclearItems.filter((item) => item.ambiguity_tag === 'Contradiction'),
    [unclearItems]
  );

  const contradictionCount = contradictionItems.length;
  const nonContradictionUnclearCount = unclearItems.length - contradictionCount;

  const conflictCount = useMemo(() => {
    if (contradictionItems.length === 0) return 0;
    const contraIds = new Set(contradictionItems.map((item) => item.id));
    const coveredByQuestion = new Set();
    let groups = 0;

    for (const q of questions) {
      if (q.category?.toLowerCase() !== 'contradiction') continue;
      const links =
        Array.isArray(q.related_item_ids) && q.related_item_ids.length > 0
          ? q.related_item_ids
          : q.related_item_id
            ? [q.related_item_id]
            : [];
      const matched = links.filter((id) => contraIds.has(id));
      if (matched.length > 0) {
        groups += 1;
        matched.forEach((id) => coveredByQuestion.add(id));
      }
    }

    for (const item of contradictionItems) {
      if (!coveredByQuestion.has(item.id)) {
        groups += 1;
      }
    }
    return groups;
  }, [contradictionItems, questions]);

  return (
    <div className="app-shell">
      <TopNav
        theme={theme}
        onToggleTheme={toggleTheme}
        hasAnalysis={Boolean(analysis) && authStatus !== 'unauthenticated'}
        analysisMode={analysis?.analysisMode}
        onReset={handleReset}
        user={user}
        isGuest={authStatus === 'guest'}
        onToggleSidebar={handleToggleSidebar}
        onShowLogin={() => setAuthStatus('unauthenticated')}
      />

      {authStatus === 'loading' ? (
        <main className="main-content auth-loading-state">
          <Loader2 size={24} className="spin" aria-hidden="true" />
          <p>Checking session...</p>
        </main>
      ) : authStatus === 'unauthenticated' ? (
        <main className="main-content">
          <LoginScreen
            onAuthenticated={handleAuthenticated}
            onContinueWithoutSaving={handleContinueWithoutSaving}
          />
        </main>
      ) : (
        <div className="workspace-with-sidebar">
          {user && (
            <HistorySidebar
              user={user}
              isDesktopCollapsed={isSidebarCollapsed}
              isMobileOpen={isMobileSidebarOpen}
              onCloseMobile={() => setIsMobileSidebarOpen(false)}
              onNewAnalysis={handleReset}
              onLogout={handleLogout}
              activeHistoryId={activeHistoryId}
              saveHistoryEnabled={saveHistoryEnabled}
              onToggleSaveHistory={handleToggleSaveHistory}
              refreshKey={historyRefreshKey}
              onSelectHistoryItem={handleOpenHistoryItem}
              onDuplicatedItem={handleDuplicatedItem}
              onDeletedHistoryId={handleDeletedHistoryId}
              onClearedAllHistory={handleClearedAllHistory}
            />
          )}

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
                duplicatePrompt={pendingDuplicate}
                onDismissDuplicatePrompt={() => setPendingDuplicate(null)}
              />
            ) : (
              <>
                <AnalysisSummaryBar
                  analysisMode={analysis.analysisMode}
                  fallbackReason={analysis.fallbackReason}
                  confirmedCount={confirmedItems.length}
                  approvedCount={approvedCount}
                  unclearCount={nonContradictionUnclearCount}
                  contradictionCount={contradictionCount}
                  conflictCount={conflictCount}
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
                    conflictCount={conflictCount}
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
      )}
    </div>
  );
}
