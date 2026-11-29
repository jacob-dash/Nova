"""Nova's server package."""
import os

# numpy's maths library (OpenBLAS) sets aside working room for one thread per processor core the moment numpy
# is imported: about 30 MB a core, close to 500 MB on a 16-core PC, held for as long as the server runs.
# Nothing here does arithmetic large enough to use that many threads (pitch tracking on short frames, the
# sound features Whisper is fed; Whisper itself has its own threads and is not affected). Four is plenty.
# Set OPENBLAS_NUM_THREADS yourself to choose another number. Must happen before numpy is first imported.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
