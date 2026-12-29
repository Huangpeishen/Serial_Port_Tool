"""开发环境启动器：无需安装包，直接运行 GUI。

用法：
    .venv\\Scripts\\python.exe run_gui.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from serialbench.ui.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
