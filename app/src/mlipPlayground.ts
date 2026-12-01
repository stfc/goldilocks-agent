// MLIP Playground's panel state, and what a chat run does to it (#140).
//
// A `run_mlip_*` call from the chat arrives as a `tool_result` event with
// the call's arguments, its result and the result's summary (graph.py's
// `_tool_result_event`). The panel then shows what the chat ran -- the
// calculation, its parameters and its structure files -- and lists the
// result like one from its own "Run calculation" button, ✦ discuss
// included. Arguments the model left out take the tools' defaults, which
// are the panel's too.

// Only MACE is actually wired up (janus-core supports more, but exposing a
// picker option that silently can't work is the same "placeholder brand"
// problem already fixed once for the model selector -- so the list only
// grows once a potential is real here, not before).
export const MLIP_MODELS = [
  { id: "mace-mp", label: "MACE-MP-0", desc: "Universal foundation model" },
];

// `session.modeState["ml-analysis"]`'s shape -- per-chat so switching chats
// doesn't leak one chat's calc-type/params/results into another (the same
// bug class fixed for structure-search's formula box).
export const DEFAULT_MLIP_STATE = {
  selectedMlipModelId: MLIP_MODELS[0].id,
  mlipCalcType: "singlepoint",
  mlipResultsList: [] as MlipResultEntry[],
  mlipStructIdx: 0,
  mlipNebInitIdx: 0,
  mlipNebFinalIdx: 1,
  mlipFmax: 0.1,
  mlipSteps: 1000,
  mlipRelaxMode: "ionic",
  mlipSupercell: 2,
  mlipDisplacement: 0.01,
  mlipMinVol: 0.95,
  mlipMaxVol: 1.05,
  mlipNVolumes: 7,
  mlipNImages: 15,
  mlipNebFmax: 0.1,
};

export type MlipState = typeof DEFAULT_MLIP_STATE;

// One row of the panel's results. `raw` differs per calculation type.
export type MlipResultEntry = {
  id: number;
  type: string;
  arch: string;
  structureName: string;
  error?: string;
  raw?: any;
  summary?: string | null;
};

export type MlipToolResult = {
  tool: string;
  args?: Record<string, unknown>;
  result?: any;
  summary?: string | null;
};

// The panel's calc type for each chat tool.
const CALC_TYPES: Record<string, string> = {
  run_mlip_singlepoint: "singlepoint",
  run_mlip_geometry_optimization: "geomopt",
  run_mlip_equation_of_state: "eos",
  run_mlip_neb: "neb",
  run_mlip_phonons: "phonons",
};

// Each tool argument and the panel field it sets.
const PARAMETER_FIELDS: Record<string, Record<string, keyof MlipState>> = {
  geomopt: { fmax: "mlipFmax", steps: "mlipSteps", relax_mode: "mlipRelaxMode" },
  eos: { min_volume: "mlipMinVol", max_volume: "mlipMaxVol", n_volumes: "mlipNVolumes" },
  neb: { n_images: "mlipNImages", fmax: "mlipNebFmax" },
  phonons: { supercell: "mlipSupercell", displacement: "mlipDisplacement" },
};

export function isMlipTool(tool: string): boolean {
  return Object.hasOwn(CALC_TYPES, tool);
}

/** The panel after a chat's `run_mlip_*` call: its calculation and parameters
 * selected (defaults for those the model left out), its structure files
 * picked when the chat still holds them (`structureNames`, the panel
 * picker's order), and its result listed first. */
export function mlipStateAfterToolResult(
  state: MlipState,
  payload: MlipToolResult,
  structureNames: readonly string[],
): MlipState {
  const type = CALC_TYPES[payload.tool];
  const args = payload.args ?? {};
  const next: MlipState = { ...state, mlipCalcType: type };
  for (const [arg, field] of Object.entries(PARAMETER_FIELDS[type] ?? {})) {
    (next as Record<string, unknown>)[field] = args[arg] ?? DEFAULT_MLIP_STATE[field];
  }
  const pick = (name: unknown, field: keyof MlipState) => {
    const index = structureNames.indexOf(String(name));
    if (index >= 0) (next as Record<string, unknown>)[field] = index;
  };
  let structureName: string;
  if (type === "neb") {
    pick(args.init_file_name, "mlipNebInitIdx");
    pick(args.final_file_name, "mlipNebFinalIdx");
    structureName = `${args.init_file_name ?? ""} → ${args.final_file_name ?? ""}`;
  } else {
    pick(args.file_name, "mlipStructIdx");
    structureName = String(args.file_name ?? "");
  }
  const error = payload.result?.error;
  const entry: MlipResultEntry = {
    id: Date.now() + Math.random(),
    type,
    arch: MLIP_MODELS[0].label,
    structureName,
    raw: error ? undefined : payload.result,
    summary: error ? null : (payload.summary ?? null),
    error,
  };
  return { ...next, mlipResultsList: [entry, ...state.mlipResultsList] };
}
