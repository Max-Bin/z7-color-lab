import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # more threads are no faster here and starve Nikon's engine

from z7colorlab.studio import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
