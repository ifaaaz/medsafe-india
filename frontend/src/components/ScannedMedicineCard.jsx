import React, { useState } from "react";

export function ScannedMedicineCard({ medicine, index, onConfirm, onEdit, onRemove }) {
  const [isEditing, setIsEditing] = useState(false);
  const [editedName, setEditedName] = useState(medicine.brand_name || "");

  const needsConfirm = Boolean(medicine.requires_confirmation);
  const isRejected = medicine.gate_status === "rejected_low_confidence";
  const confidencePct = Math.round((medicine.match_confidence ?? 0.95) * 100);

  const handleSaveEdit = () => {
    const trimmed = editedName.trim();
    if (!trimmed) return;
    onEdit(index, trimmed);
    setIsEditing(false);
  };

  return (
    <div
      className={`rounded-xl border p-4 shadow-sm transition-all ${
        needsConfirm
          ? isRejected
            ? "border-red-300 bg-red-50/40"
            : "border-amber-300 bg-amber-50/50"
          : "border-slate-200 bg-white"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          {isEditing ? (
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={editedName}
                onChange={(e) => setEditedName(e.target.value)}
                className="rounded-lg border border-slate-300 px-2.5 py-1 text-sm font-semibold text-slate-900 focus:border-teal-600 focus:outline-none"
                placeholder="Enter exact brand or salt..."
              />
              <button
                type="button"
                onClick={handleSaveEdit}
                className="rounded-lg bg-teal-600 px-3 py-1 text-xs font-semibold text-white hover:bg-teal-700"
              >
                Save
              </button>
              <button
                type="button"
                onClick={() => setIsEditing(false)}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
              >
                Cancel
              </button>
            </div>
          ) : (
            <div className="flex items-center gap-2">
              <h4 className="text-base font-bold text-slate-900">
                {medicine.brand_name}
              </h4>
              {medicine.strength && medicine.strength !== "Standard" && (
                <span className="rounded-md bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700">
                  {medicine.strength}
                </span>
              )}
              <span className="text-xs text-slate-400">({medicine.dosage_form})</span>
            </div>
          )}

          <p className="mt-0.5 text-xs text-slate-600">
            Active Salt:{" "}
            <span className="font-medium text-slate-800">
              {medicine.generic_name}
            </span>
          </p>
        </div>

        <div className="flex items-center gap-2">
          <span
            className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
              needsConfirm
                ? isRejected
                  ? "bg-red-100 text-red-700"
                  : "bg-amber-100 text-amber-800"
                : "bg-emerald-100 text-emerald-700"
            }`}
          >
            {needsConfirm ? `Verify (${confidencePct}%)` : `Verified ${confidencePct}%`}
          </span>
          <button
            type="button"
            onClick={() => onRemove(index)}
            title="Remove medicine"
            className="text-xs text-slate-400 hover:text-red-600"
          >
            ✕
          </button>
        </div>
      </div>

      {/* WHO ATC Therapeutic Class Badges */}
      {Array.isArray(medicine.who_atc) && medicine.who_atc.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {medicine.who_atc.map((atc, idx) => (
            <span
              key={idx}
              className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-800"
            >
              <span className="font-mono font-bold text-indigo-950">
                WHO ATC {atc.atc_code}
              </span>
              <span>• {atc.therapeutic_class}</span>
            </span>
          ))}
        </div>
      )}

      {/* Interactive LASA / Low-Confidence Safety Banner */}
      {needsConfirm && !isEditing && (
        <div
          className={`mt-3 rounded-lg border p-3 ${
            isRejected
              ? "border-red-200 bg-red-100/70 text-red-900"
              : "border-amber-200 bg-amber-100/70 text-amber-950"
          }`}
        >
          <p className="text-xs font-medium leading-relaxed">
            ⚠️{" "}
            {medicine.confirmation_prompt ||
              `Look-Alike / Sound-Alike (LASA) check required for "${medicine.brand_name}". Please confirm before checking interactions.`}
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => onConfirm(index)}
              className="rounded-md bg-emerald-600 px-3 py-1 text-xs font-semibold text-white hover:bg-emerald-700"
            >
              ✓ Confirm "{medicine.brand_name}"
            </button>
            <button
              type="button"
              onClick={() => setIsEditing(true)}
              className="rounded-md border border-slate-300 bg-white px-3 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              ✎ Edit Name
            </button>
          </div>
        </div>
      )}
    </div>
  );
}