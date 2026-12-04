import React from "react";

export function InteractionFindingCard({ item }) {
  const isMajor = (item.severity || "").toLowerCase() === "major";

  return (
    <div
      className={`rounded-xl border-l-4 p-4 shadow-sm ${
        isMajor
          ? "border-l-red-600 border-y border-r border-red-200 bg-red-50/40"
          : "border-l-amber-500 border-y border-r border-amber-200 bg-amber-50/40"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span
            className={`rounded-md px-2 py-0.5 text-xs font-bold uppercase tracking-wide ${
              isMajor
                ? "bg-red-600 text-white"
                : "bg-amber-500 text-slate-950"
            }`}
          >
            {item.severity}
          </span>
          <h4 className="text-sm font-bold text-slate-900">
            {item.ingredient_a} + {item.ingredient_b}
          </h4>
        </div>

        {(item.evidence_citation || item.source_name) && (
          <span className="rounded-full border border-slate-300 bg-white px-2.5 py-0.5 text-[11px] font-medium text-slate-700">
            📚 {item.evidence_citation || item.source_name}
          </span>
        )}
      </div>

      {/* 2-Hop Knowledge Graph Causal Pathway Diagram */}
      {item.causal_path && (
        <div className="mt-2.5 rounded-lg border border-slate-200 bg-slate-900 px-3 py-2 font-mono text-xs text-teal-300">
          <span className="mr-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            2-Hop Mechanism:
          </span>
          {item.causal_path}
        </div>
      )}

      <p className="mt-2.5 text-xs leading-relaxed text-slate-800">
        <span className="font-semibold">Clinical Effect: </span>
        {item.clinical_effect}
      </p>
      <p className="mt-1 text-xs leading-relaxed text-slate-700">
        <span className="font-semibold text-teal-800">Management: </span>
        {item.management_information}
      </p>
    </div>
  );
}