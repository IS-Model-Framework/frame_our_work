"""FOW: local Attention experiments and isolated Pallas simulation."""

from .bots import BotCatalog, BotEvent, builtin_catalog, pallaskernels_bot
from .domain import BotDefinition, BotTemplateInstance, RunBot, TrialStatus, WorkStatus
from .execution_gates import ExecutionGate, GateError, GateStage, RollbackPlan
from .persistent_run import PersistentRunController
from .hot_loading import HotLoadError, HotLoadRegistry, HotLoadVersion
from .store import FowStore
from .update import APP_VERSION

__version__ = APP_VERSION

__all__ = [
    "__version__",
    "BotDefinition",
    "BotCatalog",
    "BotEvent",
    "BotTemplateInstance",
    "FowStore",
    "ExecutionGate",
    "GateError",
    "GateStage",
    "RollbackPlan",
    "PersistentRunController",
    "HotLoadError",
    "HotLoadRegistry",
    "HotLoadVersion",
    "RunBot",
    "builtin_catalog",
    "pallaskernels_bot",
    "WorkStatus",
    "TrialStatus",
]
