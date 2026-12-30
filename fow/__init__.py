"""FOW: local Attention experiments and isolated Pallas simulation."""

from .bots import BotCatalog, BotEvent, builtin_catalog, pallaskernels_bot
from .domain import BotDefinition, BotTemplateInstance, RunBot, TrialStatus, WorkStatus
from .store import FowStore

__version__ = "0.13.4"

__all__ = [
    "__version__",
    "BotDefinition",
    "BotCatalog",
    "BotEvent",
    "BotTemplateInstance",
    "FowStore",
    "RunBot",
    "builtin_catalog",
    "pallaskernels_bot",
    "WorkStatus",
    "TrialStatus",
]
