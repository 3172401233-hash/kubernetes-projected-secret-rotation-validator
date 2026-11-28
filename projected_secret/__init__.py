"""离线投影 Secret 轮换校验器。

模拟 kubelet 投影卷(projected volume)的 symlink 原子切换语义,
对账每个 Pod/容器当前实际可见的凭据版本。不连接 Kubernetes API。
"""

from .models import (
    MountRecord,
    PodReadState,
    ReloadEvent,
    SecretVersion,
    TemplateRule,
    VolumeLink,
)
from .statemachine import ProjectionState, ProjectionStateMachine
from .reconciler import Reconciler, ReconcileReport

__all__ = [
    "MountRecord",
    "PodReadState",
    "ProjectionState",
    "ProjectionStateMachine",
    "Reconciler",
    "ReconcileReport",
    "ReloadEvent",
    "SecretVersion",
    "TemplateRule",
    "VolumeLink",
]
