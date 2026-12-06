"""Create the SKU embeddings once (EMBED_MODEL) and cache them in app/pilot/cache/sku_embeddings.json.
Only new or changed SKUs are embedded; run again after editing seed_data.py. Needs GEMINI_API_KEY.
(Search also builds missing embeddings on first use.)

  .venv/bin/python app/pilot/build_embeddings.py [--force]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # app/

import gemini  # noqa: E402
from pilot import embeddings  # noqa: E402

if __name__ == "__main__":
    if not gemini.key_set():
        raise SystemExit(gemini.KEY_MISSING_TEXT + ": add GEMINI_API_KEY to .env first.")
    done, total = embeddings.build(force="--force" in sys.argv)
    print(f"Embedded {done} of {total} SKUs; cache: {embeddings.CACHE}")
