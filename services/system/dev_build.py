"""Local developer-build marking. Lives on the ``dev-build`` branch only.

``OPENWHISPER_DEV_BUILD=1`` marks a source run so it cannot be mistaken for an
installed release. Packaged builds ignore the variable.
"""

import os

from config import is_frozen

DEV_BUILD_ENV = "OPENWHISPER_DEV_BUILD"


def is_dev_build() -> bool:
    return not is_frozen() and os.environ.get(DEV_BUILD_ENV) == "1"


def marked(name: str) -> str:
    """``name`` with the developer mark, unchanged outside a developer build."""
    return f"{name} (DEV)" if is_dev_build() else name
