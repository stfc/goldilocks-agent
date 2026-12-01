"""Downloads a MACE-MP foundation model into mace-torch's own cache
(`$XDG_CACHE_HOME/mace`, else `~/.cache/mace`) and prints its path.

`janus` would otherwise download the model inside the first calculation
that needs it. The agent runs this once at server startup instead
(`goldilocks_agent.tools.mlip_playground.environment.install`), using
mace-torch's own `download_mace_mp_checkpoint()`, which is also what `janus`
calls: a cached model isn't downloaded again.

Usage: python download_model.py <model>, e.g. `small`.
"""

import sys

from mace.calculators.foundations_models import download_mace_mp_checkpoint

print(download_mace_mp_checkpoint(sys.argv[1]))
