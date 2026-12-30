"""Double-clic : lance le suivi dans sa fenetre, sans terminal (fichier .pyw = pythonw)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rl_tracker  # noqa: E402

rl_tracker.main(sys.argv[1:])
