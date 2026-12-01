# Tools

The Tools sit on the right of the chat. Open one from the Tools list, or let
the chat open it: everything a Tool does can be asked for in the chat too.
The expand button at the top of the list shows the Tools full-page.

Each Tool below says what it does, what to ask the chat, and where it is
available.

## Find in Databases

**What it does.** Searches Materials Project, Materials Cloud, NOMAD and
JARVIS for a chemical formula. Entries that are the same structure are
grouped, and the lowest-energy structure in each database is marked. Import a
result to use it in the chat and the other Tools.

**In the chat.** "Find NaCl in the databases", then "use the Materials Cloud
one". The chat fetches the structure as a file, which DFT Workbench and MLIP
Playground can then open.

**Where.** Both. Materials Project needs your own free API key
([Configuration](configuration.md#api-keys)), so the website doesn't search
it; without a key, the local version skips it too.

## DFT Workbench

**What it does.** goldilocks-core's
[Workbench](https://stfc.github.io/goldilocks-core/workbench/), built in.
Open a structure, pick a calculation (single point, relaxation, band
structure, phonons, ...), and goldilocks-core recommends every Quantum
ESPRESSO setting. Its cards:

- **Structure Setup**: the structure, the code, the calculation and the HPC
  profile.
- **Analysis**: what goldilocks-core found about the structure, such as
  whether it is a metal or magnetic.
- **Advisors**: each recommended setting (functional, cutoffs, k-points,
  smearing, pseudopotentials, ...), with where it came from. Change any of
  them here.
- **Magnetic Orderings**, for a spin-polarized calculation: the possible
  orderings. **Run mMACE** ranks them by energy.
- **Bundle**: the input files, to download.

In the Tools panel the cards are tabs; full-page they sit side by side.

**In the chat.** Attach a structure and say "open this in DFT Workbench and
review it". A card in the chat shows each recommended setting and its source.
Then, for example:

- "do a phonon calculation", "walltime 24 hours", "use cold smearing": the
  chat changes the setting, and the panel shows the change;
- "what can I change?": it lists the settings and their options;
- "which magnetic orderings are there?": it lists them. To rank them, use
  Run mMACE in the card;
- "generate the input files": the bundle appears under **Files** in the
  message box.

The chat only sets values you give it. Everything else comes from
goldilocks-core, never from the model.
[How settings are chosen](https://stfc.github.io/goldilocks-core/science/)
explains goldilocks-core's choices.

**Where.** Both.

## Post Analysis

**What it does.** Plots results you have already calculated. For now that is
phonon band structures, from a phonopy `band.yaml`.

**In the chat.** Attach an output file, for example a `pw.out`, and ask what
it means.

**Where.** Both.

## MLIP Playground

**What it does.** Runs the MACE machine-learned interatomic potential on a
structure:

- single-point energy, forces and stress;
- geometry optimisation;
- equation of state;
- NEB, between two structures;
- phonons.

Structures can have up to 500 atoms (counting a phonon calculation's
supercell), and NEB up to 15 images.

**In the chat.** "Relax Si.cif with MACE", or "compute the phonons of this
structure". The chat runs it on a structure file you attached or it fetched,
after asking you first. The panel then shows the calculation, its settings,
the structure and the result.

**Where.** The local version only.

## Not available yet

- **AiiDAlab-QE** will run Quantum ESPRESSO through AiiDAlab's QE app. The
  local version lists it, and its panel says it is coming soon.
- **Beyond DFT** (GW, BSE, QMC, TDDFT, DFT+DMFT and more) is shown in the
  full-page Tools view, but can't be opened yet.
