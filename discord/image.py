"""Picture making for the Discord bridge's !image command (see bridge.mjs).

The bridge runs this once per command, with Nova's own Python:

    image.py SHAPE QUALITY words of the description...

SHAPE is auto, square, portrait or landscape; QUALITY is low, medium, high or
"-" for the usual one. It prints one line of JSON: {"path": "..."} for the
file that was made, or {"error": "..."} with a plain reason. The work, the
API key and the error wording are all in plugins/image_gen.py, the same code
Nova's generate_image tool runs; the key never passes through the bridge."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main(args):
    if len(args) < 3:
        return {"error": "Say what the picture should show."}
    try:
        spec = importlib.util.spec_from_file_location("nova_plugin_image_gen", ROOT / "plugins" / "image_gen.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        try:
            cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
        quality = "" if args[1] == "-" else args[1]
        try:
            return {"path": str(module.create(" ".join(args[2:]), args[0], quality, cfg))}
        except module.ImageError as e:
            return {"error": str(e)}
    except Exception as e:  # never a traceback, and never the exception's own text
        return {"error": f"The picture could not be made ({type(e).__name__})."}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:])))
