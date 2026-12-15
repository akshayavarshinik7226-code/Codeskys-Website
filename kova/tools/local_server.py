"""Start Codeskys without Flask's development reloader for Windows one-click startup."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kova import create_app


app = create_app()

if __name__ == "__main__":
    # The process that listens on the port, for STOP-CODESKYS.bat (the venv launcher is only its parent).
    (Path(app.config["INSTANCE_DIR"]) / "codeskys.pid").write_text(str(os.getpid()), encoding="ascii")
    app.run(host=os.environ.get("KOVA_HOST", "127.0.0.1"),
            port=int(os.environ.get("KOVA_PORT", "5000")),
            debug=False, use_reloader=False)
