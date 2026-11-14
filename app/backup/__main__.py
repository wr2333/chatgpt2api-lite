"""``python -m app.backup`` 入口：只委托给 :func:`app.backup.cli.main`。"""

from __future__ import annotations

from app.backup.cli import main

raise SystemExit(main())
