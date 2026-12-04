import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { IndianRupee, ShieldAlert, Check, Pencil, BookOpen, GitBranch } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { useLanguage } from '../context/LanguageContext';
import { SearchBar } from '../components/SearchBar';
import { MedicineCard } from '../components/MedicineCard';
import { InteractionCard } from '../components/InteractionCard';
import { StatusBadge } from '../components/StatusBadge';
import { CaregiverAudioSummary } from '../components/CaregiverAudioSummary';
import { LifestyleConditionChecker } from '../components/LifestyleConditionChecker';
import { DailyPillOrganizer } from '../components/DailyPillOrganizer';
import { ClinicalSafetyScorecard } from '../components/ClinicalSafetyScorecard';

interface PrescriptionRecord {
  id: number;
  index: number;
  uploadedAt: string;
  medicines: any[];
}

export const PrescriptionScannerPage: React.FC = () => {
  const navigate = useNavigate();
  const { user } = useAuth();
  const { t } = useLanguage();
  const [prescriptions, setPrescriptions] = useState<PrescriptionRecord[]>([]);
  const [combinedAnalysis, setCombinedAnalysis] = useState<any>(null);
  const [checkingInteractions, setCheckingInteractions] = useState<boolean>(false);

  // Track inline editing state for LASA / low-confidence medicines: "rxId-medIdx"
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState<string>('');

  const handleNewPrescriptionScan = (data: any) => {
    const newRecord: PrescriptionRecord = {
      id: Date.now(),
      index: prescriptions.length + 1,
      uploadedAt: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
      medicines: data.detected_medicines || [],
    };

    setPrescriptions((prev) => [...prev, newRecord]);
  };

  const handleRemovePrescription = (id: number) => {
    setPrescriptions((prev) => prev.filter((p) => p.id !== id));
  };

  const handleClearAll = () => {
    setPrescriptions([]);
    setCombinedAnalysis(null);
    setEditingKey(null);
  };

  // Human-in-the-loop LASA Gate: User confirms OCR read is accurate
  const handleConfirmMedicine = (rxId: number, medIdx: number) => {
    setPrescriptions((prev) =>
      prev.map((rx) =>
        rx.id !== rxId
          ? rx
          : {
              ...rx,
              medicines: rx.medicines.map((m, idx) =>
                idx === medIdx
                  ? { ...m, requires_confirmation: false, gate_status: 'user_confirmed' }
                  : m
              ),
            }
      )
    );
  };

  // Human-in-the-loop LASA Gate: User corrects misread medicine name inline
  const handleSaveEditedMedicine = (rxId: number, medIdx: number) => {
    const trimmed = editDraft.trim();
    if (!trimmed) return;

    setPrescriptions((prev) =>
      prev.map((rx) =>
        rx.id !== rxId
          ? rx
          : {
              ...rx,
              medicines: rx.medicines.map((m, idx) =>
                idx === medIdx
                  ? {
                      ...m,
                      brand_name: trimmed,
                      generic_name: trimmed,
                      active_ingredients: [trimmed],
                      requires_confirmation: false,
                      gate_status: 'user_edited',
                    }
                  : m
              ),
            }
      )
    );
    setEditingKey(null);
    setEditDraft('');
  };

  const hasUnconfirmedLasa = prescriptions.some((rx) =>
    rx.medicines.some((med: any) => Boolean(med?.requires_confirmation))
  );

  const allDetectedBrands = Array.from(
    new Set(
      prescriptions.flatMap((rx) =>
        rx.medicines
          .map((med: any) =>
            typeof med === 'string'
              ? med
              : med.brand_name || med.name || med.medicine_name || med.generic_name
          )
          .filter(Boolean)
      )
    )
  );

  const handleCompareGenericPrices = () => {
    navigate('/generic-saver', {
      state: { medicines: allDetectedBrands },
    });
  };

  useEffect(() => {
    if (prescriptions.length === 0) {
      setCombinedAnalysis(null);
      return;
    }

    // Pause automatic Knowledge Graph interaction check until user confirms/edits any flagged LASA medicine
    if (hasUnconfirmedLasa) {
      return;
    }

    const evaluateCrossPrescriptionInteractions = async () => {
      setCheckingInteractions(true);

      const allIngredients: string[] = [];
      prescriptions.forEach((rx) => {
        rx.medicines.forEach((med: any) => {
          const ings = med.active_ingredients || med.ingredients || [];
          ings.forEach((ing: any) => {
            allIngredients.push(typeof ing === 'string' ? ing : ing.name);
          });
        });
      });

      try {
        const response = await fetch(
          `${import.meta.env.VITE_API_URL || 'http://localhost:8000'}/api/v1/interactions/check-regimen`,
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ active_ingredients: allIngredients }),
          }
        );

        if (response.ok) {
          const result = await response.json();
          setCombinedAnalysis(result);
        }
      } catch (err) {
        console.error('Failed to evaluate cross-prescription interactions:', err);
      } finally {
        setCheckingInteractions(false);
      }
    };

    evaluateCrossPrescriptionInteractions();
  }, [prescriptions, hasUnconfirmedLasa]);

  const activeStep = prescriptions.length === 0 ? 1 : combinedAnalysis ? 2 : 1;

  return (
    <div className="container mx-auto px-1 sm:px-4 py-2 sm:py-4 max-w-5xl">
      {/* Header & Top Actions */}
      <div className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-3 mb-5">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold text-slate-900">
            {t.scannerPageTitle}
          </h1>
          <p className="text-xs sm:text-sm text-slate-600 mt-0.5">
            {t.scannerPageSubtitle}
          </p>
        </div>
        {prescriptions.length > 0 && (
          <div className="grid grid-cols-2 sm:flex items-center gap-2 print:hidden">
            <button
              type="button"
              onClick={handleCompareGenericPrices}
              className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 text-xs sm:text-sm font-semibold text-white bg-emerald-600 rounded-xl hover:bg-emerald-700 shadow-sm transition cursor-pointer"
            >
              <IndianRupee className="w-4 h-4 shrink-0" />
              <span className="truncate">
                {allDetectedBrands.length > 0
                  ? `${t.genericPricesBtn} (${allDetectedBrands.length})`
                  : t.genericPricesBtn}
              </span>
            </button>
            <button
              type="button"
              onClick={handleClearAll}
              className="px-3 py-2 text-xs sm:text-sm font-medium text-rose-600 border border-rose-300 rounded-xl hover:bg-rose-50 transition cursor-pointer"
            >
              {t.clearAllBtn}
            </button>
          </div>
        )}
      </div>

      {/* 3-Step Clinical Workflow Stepper */}
      <div className="grid grid-cols-3 gap-2 sm:gap-3 mb-5 print:hidden">
        {[
          { step: 1, title: t.step1Title, desc: t.step1Desc },
          { step: 2, title: t.step2Title, desc: t.step2Desc },
          { step: 3, title: t.step3Title, desc: t.step3Desc },
        ].map(({ step, title, desc }) => {
          const isCompleted = activeStep > step;
          const isCurrent = activeStep === step;
          return (
            <div
              key={step}
              className={`p-2.5 sm:p-3 rounded-2xl border transition ${
                isCurrent
                  ? 'bg-teal-50/90 border-teal-500 shadow-2xs'
                  : isCompleted
                  ? 'bg-emerald-50/60 border-emerald-200'
                  : 'bg-white border-slate-200 opacity-75'
              }`}
            >
              <div className="flex items-center gap-1.5 sm:gap-2">
                <span
                  className={`w-5 h-5 sm:w-6 sm:h-6 rounded-full text-[11px] sm:text-xs font-bold flex items-center justify-center shrink-0 ${
                    isCurrent
                      ? 'bg-teal-700 text-white'
                      : isCompleted
                      ? 'bg-emerald-600 text-white'
                      : 'bg-slate-200 text-slate-600'
                  }`}
                >
                  {step}
                </span>
                <span className="text-xs sm:text-sm font-bold text-slate-900 truncate">{title}</span>
              </div>
              <p className="text-[11px] text-slate-500 mt-1 hidden sm:block">{desc}</p>
            </div>
          );
        })}
      </div>

      {/* Upload Box for Next Prescription */}
      <div className="bg-teal-50/50 p-4 rounded-2xl border border-teal-100 mb-6 print:hidden">
        <p className="text-xs sm:text-sm font-semibold text-teal-950 mb-1.5">
          {prescriptions.length === 0
            ? t.uploadStep1Prompt
            : `${t.uploadNextStepPrefix} #${prescriptions.length + 1}: ${t.uploadNextStepPrompt}`}
        </p>
        <SearchBar onSearchResult={handleNewPrescriptionScan} />
      </div>

      {/* Pending LASA Safety Gate Notice */}
      {hasUnconfirmedLasa && (
        <div className="mb-6 p-4 rounded-2xl border border-amber-300 bg-amber-50 text-amber-950 flex items-start gap-3 shadow-2xs">
          <ShieldAlert className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
          <div className="text-xs sm:text-sm">
            <p className="font-bold">Human-in-the-Loop LASA Safety Gate Active</p>
            <p className="text-amber-800 mt-0.5">
              One or more scanned medicines matched a Look-Alike/Sound-Alike (LASA) brand or had medium OCR confidence. Please click <strong>Confirm</strong> or <strong>Edit</strong> on the highlighted card below before running the interaction report.
            </p>
          </div>
        </div>
      )}

      {/* Combined Cross-Prescription Safety Alert Banner */}
      {combinedAnalysis && !hasUnconfirmedLasa && (
        <div className="mb-8 p-4 sm:p-5 rounded-2xl border border-slate-200 bg-white shadow-sm space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
            <div>
              <h2 className="text-base sm:text-lg font-bold text-slate-900">
                {t.combinedReportTitle} ({prescriptions.length}{' '}
                {prescriptions.length === 1 ? t.prescriptionSingular : t.prescriptionPlural})
              </h2>
              <p className="text-xs text-slate-500">
                {t.crossCheckingLabel}: {combinedAnalysis.total_ingredients_checked}{' '}
                {t.uniqueActiveIngredientsLabel}
              </p>
            </div>
            <StatusBadge
              status={checkingInteractions ? t.checkingStatus : combinedAnalysis.safety_status}
            />
          </div>

          {/* Executive Deterministic Safety Score Gauge + Duplicate Salt Guard + Print Handover */}
          <ClinicalSafetyScorecard
            prescriptions={prescriptions}
            combinedAnalysis={combinedAnalysis}
            allBrands={allDetectedBrands}
          />

          {combinedAnalysis.interactions?.length === 0 ? (
            <div className="p-4 bg-emerald-50 border border-emerald-200 rounded-xl text-emerald-800 text-xs sm:text-sm">
              ✓ <strong>{t.noInteractionsTitle}:</strong> {t.noInteractionsDesc}
            </div>
          ) : (
            <div className="space-y-3">
              <p className="text-xs sm:text-sm font-semibold text-rose-700">
                ⚠️ {t.interactionsFoundPrefix}: {combinedAnalysis.total_interactions_found}{' '}
                {t.interactionsFoundSuffix}
              </p>
              {combinedAnalysis.interactions.map((item: any, idx: number) => (
                <div key={idx} className="space-y-2">
                  <InteractionCard
                    ingredientA={item.ingredient_a}
                    ingredientB={item.ingredient_b}
                    severity={item.severity}
                    description={item.interaction_description}
                    management={item.management_information}
                  />

                  {/* 2-Hop Knowledge Graph Plain-English Summary, Pathway & Regulatory Citation Strip */}
                  {(item.plain_summary || item.causal_path || item.evidence_citation || item.source_name) && (
                    <div className="ml-2 sm:ml-4 p-3.5 rounded-xl border border-slate-200 bg-slate-900 text-slate-100 space-y-2">
                      {item.plain_summary && (
                        <p className="text-xs sm:text-sm font-medium text-white leading-relaxed">
                          💡 {item.plain_summary}
                        </p>
                      )}
                      {item.causal_path && (
                        <div className="flex items-start gap-2 font-mono text-[11px] text-teal-300 bg-slate-800/80 px-2.5 py-1.5 rounded-lg">
                          <GitBranch className="w-3.5 h-3.5 text-teal-400 shrink-0 mt-0.5" />
                          <span>{item.causal_path}</span>
                        </div>
                      )}
                      {(item.evidence_citation || item.source_name) && (
                        <div className="flex items-center gap-1.5 text-[11px] text-slate-300">
                          <BookOpen className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                          <span>
                            Provenance:{' '}
                            <strong className="text-white">
                              {item.evidence_citation || item.source_name}
                            </strong>
                          </span>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Food Timing, Alcohol & Auto-Linked Login Health Condition Check */}
          <LifestyleConditionChecker
            medicines={allDetectedBrands}
            initialConditions={user?.savedConditions || []}
          />

          {/* Visual Morning / Afternoon / Night Pill Organizer + WhatsApp Caregiver Share */}
          <DailyPillOrganizer medicines={allDetectedBrands} />

          {/* Multilingual Caregiver Voice Readout (English, Kannada, Hindi) */}
          <div className="print:hidden">
            <CaregiverAudioSummary
              medicines={allDetectedBrands}
              safetyStatus={combinedAnalysis.safety_status}
              interactionsCount={combinedAnalysis.total_interactions_found || 0}
              interactions={combinedAnalysis.interactions || []}
            />
          </div>
        </div>
      )}

      {/* Individual Prescriptions Breakdown */}
      <div className="space-y-5">
        {prescriptions.map((rx) => (
          <div key={rx.id} className="p-4 sm:p-5 border border-slate-200 rounded-2xl bg-slate-50/70">
            <div className="flex justify-between items-center mb-3">
              <div>
                <h3 className="text-sm sm:text-base font-bold text-slate-900">
                  {rx.index === 1
                    ? t.rxBaselineLabel
                    : `${t.rxConsultationLabel} #${rx.index}`}
                </h3>
                <span className="text-xs text-slate-500">
                  {t.scannedAtLabel} {rx.uploadedAt}
                </span>
              </div>
              <button
                type="button"
                onClick={() => handleRemovePrescription(rx.id)}
                className="text-xs text-slate-500 hover:text-rose-600 underline cursor-pointer print:hidden"
              >
                {t.removeBtn}
              </button>
            </div>

            {rx.medicines.length === 0 ? (
              <p className="text-xs sm:text-sm text-slate-500 italic">
                {t.noMatchingMedsFound}
              </p>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 sm:gap-4">
                {rx.medicines.map((med: any, idx: number) => {
                  const cardKey = `${rx.id}-${idx}`;
                  const isEditing = editingKey === cardKey;
                  const needsConfirm = Boolean(med.requires_confirmation);
                  const confidencePct = Math.round((med.match_confidence ?? 0.95) * 100);

                  return (
                    <div
                      key={idx}
                      className={`rounded-2xl p-2.5 transition ${
                        needsConfirm
                          ? 'bg-amber-50/80 border-2 border-amber-300'
                          : 'bg-white/60 border border-slate-200/80'
                      }`}
                    >
                      <MedicineCard
                        brandName={med.brand_name}
                        genericName={med.generic_name}
                        strength={med.strength}
                        ingredients={med.active_ingredients}
                      />

                      {/* WHO ATC Therapeutic Class Pills + OCR Confidence */}
                      <div className="mt-2 flex flex-wrap items-center gap-1.5 px-1">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                            needsConfirm
                              ? 'bg-amber-200 text-amber-900'
                              : 'bg-emerald-100 text-emerald-800'
                          }`}
                        >
                          {needsConfirm ? `Verify (${confidencePct}%)` : `OCR ${confidencePct}%`}
                        </span>

                        {Array.isArray(med.who_atc) &&
                          med.who_atc.map((atc: any, atcIdx: number) => (
                            <span
                              key={atcIdx}
                              className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[10px] font-medium text-indigo-800"
                            >
                              <strong className="font-mono text-indigo-950">
                                ATC {atc.atc_code}
                              </strong>
                              <span>• {atc.therapeutic_class}</span>
                            </span>
                          ))}
                      </div>

                      {/* Interactive LASA / Low-Confidence Confirmation Banner */}
                      {needsConfirm && (
                        <div className="mt-2.5 p-2.5 rounded-xl bg-amber-100/90 border border-amber-300 text-amber-950 space-y-2">
                          <p className="text-[11px] font-medium leading-snug">
                            ⚠️{' '}
                            {med.confirmation_prompt ||
                              `LASA safety check required for "${med.brand_name}". Please confirm or edit.`}
                          </p>

                          {isEditing ? (
                            <div className="flex items-center gap-1.5">
                              <input
                                type="text"
                                value={editDraft}
                                onChange={(e) => setEditDraft(e.target.value)}
                                className="flex-1 rounded-lg border border-amber-400 bg-white px-2.5 py-1 text-xs font-semibold text-slate-900 focus:outline-none"
                                placeholder="Correct medicine name..."
                              />
                              <button
                                type="button"
                                onClick={() => handleSaveEditedMedicine(rx.id, idx)}
                                className="rounded-lg bg-teal-700 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-teal-800 cursor-pointer"
                              >
                                Save
                              </button>
                              <button
                                type="button"
                                onClick={() => setEditingKey(null)}
                                className="rounded-lg bg-white px-2 py-1 text-[11px] text-slate-600 border border-slate-300 cursor-pointer"
                              >
                                Cancel
                              </button>
                            </div>
                          ) : (
                            <div className="flex flex-wrap gap-2">
                              <button
                                type="button"
                                onClick={() => handleConfirmMedicine(rx.id, idx)}
                                className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-emerald-700 cursor-pointer"
                              >
                                <Check className="w-3.5 h-3.5" />
                                Confirm "{med.brand_name}"
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  setEditingKey(cardKey);
                                  setEditDraft(med.brand_name || '');
                                }}
                                className="inline-flex items-center gap-1 rounded-lg bg-white border border-slate-300 px-2.5 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-50 cursor-pointer"
                              >
                                <Pencil className="w-3 h-3" />
                                Edit Name
                              </button>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
};

export default PrescriptionScannerPage;