"""对账器:根据输入快照计算每个 Pod/容器当前可见凭据。

对账步骤(对每个挂载点):
  1. 以应用最近一次读取的版本作为挂载后的初始可见版本;
  2. 若 `..data` 当前指向其他版本,视为发生了一次 symlink 原子切换;
  3. 按时间顺序应用该挂载点的应用重载事件;
  4. 若 Secret 已删除且投影为空,进入 ORPHANED(应用持有缓存)。

输出:每个挂载点的可见凭据、旧凭据 Pod 列表、刷新顺序、回滚边界。
"""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .models import (
    MountRecord,
    PodReadState,
    ReloadEvent,
    SecretVersion,
    TemplateRule,
    VolumeLink,
)
from .statemachine import ProjectionState, ProjectionStateMachine

MountKey = Tuple[str, str, str]  # (pod, container, mount_path)


@dataclass(frozen=True)
class VisibleCredential:
    """某挂载点当前对应用可见的凭据。""" 

    pod: str
    container: str
    mount_path: str
    version: Optional[str]
    data: Optional[Dict[str, str]]
    state: ProjectionState
    cached_only: bool  # True 表示该版本已不在集群中,仅凭应用缓存存活


@dataclass(frozen=True)
class StalePod:
    pod: str
    container: str
    mount_path: str
    visible_version: Optional[str]
    expected_version: Optional[str]
    state: ProjectionState
    last_read_at: float


@dataclass(frozen=True)
class RollbackBoundary:
    """回滚边界:只有仍保留在磁盘版本目录中的版本可以回滚。""" 

    restorable_versions: Tuple[str, ...]
    oldest_restorable: Optional[str]
    unrecoverable_versions: Tuple[str, ...]


@dataclass
class ReconcileReport:
    visible: Dict[MountKey, VisibleCredential] = field(default_factory=dict)
    stale_pods: List[StalePod] = field(default_factory=list)
    refresh_order: List[StalePod] = field(default_factory=list)
    rollback_boundary: RollbackBoundary = RollbackBoundary((), None, ())


class Reconciler(object):
    def __init__(self, secrets, volume_links, mounts, pod_reads,
                 template_rules, reload_events):
        # type: (List[SecretVersion], List[VolumeLink], List[MountRecord], List[PodReadState], List[TemplateRule], List[ReloadEvent]) -> None
        self._secrets = list(secrets)
        self._links = list(volume_links)
        self._mounts = {(m.pod, m.container, m.mount_path): m for m in mounts}
        self._reads = {(r.pod, r.container, r.mount_path): r for r in pod_reads}
        self._rules = list(template_rules)
        self._events = list(reload_events)

        self._by_version = {}  # type: Dict[str, SecretVersion]
        for s in self._secrets:
            self._by_version[s.version] = s
        self._version_order = self._build_version_order()

    def reconcile(self):
        # type: () -> ReconcileReport
        report = ReconcileReport()
        events_by_mount = self._group_events()
        latest_live = self._latest_live_version()

        for link in sorted(self._links,
                           key=lambda l: (l.pod, l.container, l.mount_path)):
            key = (link.pod, link.container, link.mount_path)
            machine = self._replay(key, link, events_by_mount.get(key, []))
            visible = self._visible_credential(key, machine)
            report.visible[key] = visible
            if visible.version != latest_live:
                report.stale_pods.append(StalePod(
                    pod=link.pod,
                    container=link.container,
                    mount_path=link.mount_path,
                    visible_version=visible.version,
                    expected_version=latest_live,
                    state=machine.state,
                    last_read_at=self._last_read_at(key),
                ))

        report.refresh_order = self._refresh_order(report.stale_pods)
        report.rollback_boundary = self._rollback_boundary()
        return report

    # ---- 内部步骤 ----

    def _replay(self, key, link, events):
        # type: (MountKey, VolumeLink, List[ReloadEvent]) -> ProjectionStateMachine
        pod, container, mount_path = key
        machine = ProjectionStateMachine(pod, container, mount_path)
        read = self._reads.get(key)
        initial = read.last_read_version if read else None
        machine.mount(initial)
        if link.data_target != initial:
            machine.switch_symlink(link.data_target)
        for event in events:
            machine.record_reload(event.version, event.success)
        secret = self._by_version.get(link.data_target) if link.data_target else None
        if link.data_target is None or (secret is not None and secret.deleted):
            machine.secret_deleted()
        return machine

    def _visible_credential(self, key, machine):
        # type: (MountKey, ProjectionStateMachine) -> VisibleCredential
        pod, container, mount_path = key
        version = machine.visible_version
        secret = self._by_version.get(version) if version else None
        cached_only = secret is None or secret.deleted
        return VisibleCredential(
            pod=pod,
            container=container,
            mount_path=mount_path,
            version=version,
            data=dict(secret.data) if secret is not None else None,
            state=machine.state,
            cached_only=cached_only and version is not None,
        )

    def _refresh_order(self, stale_pods):
        # type: (List[StalePod]) -> List[StalePod]
        """刷新顺序:缓存最旧的优先,其次按挂载时间,再按名字保证确定性。"""
        def sort_key(sp):
            mount = self._mounts.get((sp.pod, sp.container, sp.mount_path))
            mounted_at = mount.mounted_at if mount else float("inf")
            return (sp.last_read_at, mounted_at, sp.pod, sp.container,
                    sp.mount_path)
        return sorted(stale_pods, key=sort_key)

    def _rollback_boundary(self):
        # type: () -> RollbackBoundary
        restorable = set()
        for link in self._links:
            restorable.update(link.retained)
            if link.data_target is not None:
                restorable.add(link.data_target)
        ordered = sorted(restorable, key=self._version_sort_key)
        oldest = ordered[0] if ordered else None
        unrecoverable = [
            s.version for s in self._sorted_secrets()
            if s.version not in restorable
        ]
        return RollbackBoundary(
            restorable_versions=tuple(ordered),
            oldest_restorable=oldest,
            unrecoverable_versions=tuple(unrecoverable),
        )

    # ---- 工具 ----

    def _group_events(self):
        # type: () -> Dict[MountKey, List[ReloadEvent]]
        grouped = defaultdict(list)  # type: Dict[MountKey, List[ReloadEvent]]
        for event in self._events:
            key = (event.pod, event.container, event.mount_path)
            grouped[key].append(event)
        for key in grouped:
            grouped[key].sort(key=lambda e: e.at)
        return dict(grouped)

    def _latest_live_version(self):
        # type: () -> Optional[str]
        live = [s for s in self._secrets if not s.deleted]
        if not live:
            return None
        return max(live, key=self._secret_sort_key).version

    def _build_version_order(self):
        # type: () -> Dict[str, Tuple[float, str]]
        return {s.version: (s.created_at, s.version) for s in self._secrets}

    def _version_sort_key(self, version):
        # type: (str) -> Tuple[float, str]
        return self._version_order.get(version, (float("inf"), version))

    def _secret_sort_key(self, secret):
        # type: (SecretVersion) -> Tuple[float, str]
        return (secret.created_at, secret.version)

    def _sorted_secrets(self):
        # type: () -> List[SecretVersion]
        return sorted(self._secrets, key=self._secret_sort_key)

    def _last_read_at(self, key):
        # type: (MountKey) -> float
        read = self._reads.get(key)
        return read.last_read_at if read else float("inf")
