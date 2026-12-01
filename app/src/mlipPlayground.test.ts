// The MLIP Playground panel follows what the chat ran (#140).

import { describe, expect, it } from "vitest";
import { DEFAULT_MLIP_STATE, isMlipTool, mlipStateAfterToolResult } from "./mlipPlayground";

const NAMES = ["Si.cif", "NaCl.cif", "Al_init.cif", "Al_final.cif"];

describe("mlipStateAfterToolResult", () => {
  it("selects the calculation and structure the chat ran and lists its result", () => {
    const state = mlipStateAfterToolResult(
      DEFAULT_MLIP_STATE,
      {
        tool: "run_mlip_singlepoint",
        args: { file_name: "NaCl.cif" },
        result: { energy: -3.28, forces: [], stress: [] },
        summary: "Single-point energy: -3.2800 eV.",
      },
      NAMES,
    );

    expect(state.mlipCalcType).toBe("singlepoint");
    expect(state.mlipStructIdx).toBe(1);
    expect(state.mlipResultsList).toHaveLength(1);
    expect(state.mlipResultsList[0]).toMatchObject({
      type: "singlepoint",
      structureName: "NaCl.cif",
      raw: { energy: -3.28 },
      summary: "Single-point energy: -3.2800 eV.",
    });
  });

  it("takes the call's parameters, and the defaults for those left out", () => {
    const changed = { ...DEFAULT_MLIP_STATE, mlipSteps: 50, mlipRelaxMode: "full" };

    const state = mlipStateAfterToolResult(
      changed,
      { tool: "run_mlip_geometry_optimization", args: { file_name: "Si.cif", fmax: 0.05 } },
      NAMES,
    );

    expect(state.mlipCalcType).toBe("geomopt");
    expect(state.mlipFmax).toBe(0.05);
    expect(state.mlipSteps).toBe(1000);
    expect(state.mlipRelaxMode).toBe("ionic");
  });

  it("picks NEB's two endpoints and names both in the result", () => {
    const state = mlipStateAfterToolResult(
      DEFAULT_MLIP_STATE,
      {
        tool: "run_mlip_neb",
        args: { init_file_name: "Al_init.cif", final_file_name: "Al_final.cif", n_images: 5 },
        result: { barrier: 0.76 },
        summary: "NEB barrier: 0.7600 eV.",
      },
      NAMES,
    );

    expect(state.mlipCalcType).toBe("neb");
    expect([state.mlipNebInitIdx, state.mlipNebFinalIdx]).toEqual([2, 3]);
    expect(state.mlipNImages).toBe(5);
    expect(state.mlipNebFmax).toBe(0.1);
    expect(state.mlipResultsList[0].structureName).toBe("Al_init.cif → Al_final.cif");
  });

  it("keeps the picked structure when the chat no longer holds the file", () => {
    const picked = { ...DEFAULT_MLIP_STATE, mlipStructIdx: 2 };

    const state = mlipStateAfterToolResult(
      picked,
      { tool: "run_mlip_phonons", args: { file_name: "gone.cif", supercell: 3 } },
      NAMES,
    );

    expect(state.mlipStructIdx).toBe(2);
    expect(state.mlipSupercell).toBe(3);
    expect(state.mlipResultsList[0].structureName).toBe("gone.cif");
  });

  it("lists a refused or failed run as an error, newest first, with nothing to discuss", () => {
    const earlier = mlipStateAfterToolResult(
      DEFAULT_MLIP_STATE,
      { tool: "run_mlip_singlepoint", args: { file_name: "Si.cif" }, result: { energy: -5.4 } },
      NAMES,
    );

    const state = mlipStateAfterToolResult(
      earlier,
      {
        tool: "run_mlip_equation_of_state",
        args: { file_name: "Si.cif" },
        result: { error: "User declined to run this calculation." },
      },
      NAMES,
    );

    expect(state.mlipResultsList.map((entry) => entry.type)).toEqual(["eos", "singlepoint"]);
    expect(state.mlipResultsList[0]).toMatchObject({
      error: "User declined to run this calculation.",
      raw: undefined,
      summary: null,
    });
  });
});

describe("isMlipTool", () => {
  it("recognises the five MLIP chat tools only", () => {
    expect(isMlipTool("run_mlip_phonons")).toBe(true);
    expect(isMlipTool("dft_open_structure")).toBe(false);
  });
});
