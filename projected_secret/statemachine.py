"""单个 (pod, container, mount_path) 投影挂载的状态机。

状态语义:
  PENDING        卷已声明但尚未挂载/尚未投影任何版本
  CURRENT        应用可见版本 == `..data` 指向的投影版本
  STALE          symlink 已原子切换到新版本,应用尚未重读
  RELOAD_FAILED  应用重载失败,仍持有旧凭据(在成功重载前锁存)
  ORPHANED       Secret 已删除,投影为空,应用持有缓存凭据
  UNMOUNTED      卷已卸载
"""

from enum import Enum
from typing import Optional


class ProjectionState(Enum):
    PENDING = "PENDING"
    CURRENT = "CURRENT"
    STALE = "STALE"
    RELOAD_FAILED = "RELOAD_FAILED"
    ORPHANED = "ORPHANED"
    UNMOUNTED = "UNMOUNTED"


class ProjectionStateMachine(object):
    def __init__(self, pod, container, mount_path):
        # type: (str, str, str) -> None
        self.pod = pod
        self.container = container
        self.mount_path = mount_path
        self.projected_version = None  # type: Optional[str]
        self.visible_version = None  # type: Optional[str]
        self.state = ProjectionState.PENDING
        self._reload_failed = False

    def mount(self, version):
        # type: (Optional[str]) -> None
        """卷挂载并完成首次投影,应用读取到初始版本。"""
        self.projected_version = version
        self.visible_version = version
        self._reload_failed = False
        self._reevaluate()

    def switch_symlink(self, version):
        # type: (Optional[str]) -> None
        """kubelet 写入新版本目录后原子切换 `..data` symlink。

        切换是原子的:读者要么看到旧版本目录,要么看到新版本目录,
        不会看到中间态。切换后应用缓存立即过期。
        """
        self.projected_version = version
        self._reload_failed = False
        self._reevaluate()

    def record_reload(self, version, success):
        # type: (str, bool) -> None
        """记录一次应用重载。失败时可见版本不变并锁存失败态。"""
        if success:
            self.visible_version = version
            self._reload_failed = False
        else:
            self._reload_failed = True
        self._reevaluate()

    def secret_deleted(self):
        # type: () -> None
        """Secret 被删除:kubelet 清空投影,应用保留缓存凭据。"""
        self.projected_version = None
        self._reevaluate()

    def unmount(self):
        # type: () -> None
        self.projected_version = None
        self.visible_version = None
        self._reload_failed = False
        self.state = ProjectionState.UNMOUNTED

    def _reevaluate(self):
        # type: () -> None
        if self.projected_version is None:
            if self.visible_version is None:
                self.state = ProjectionState.PENDING
            else:
                self.state = ProjectionState.ORPHANED
            return
        if self.visible_version == self.projected_version:
            self.state = ProjectionState.CURRENT
        elif self._reload_failed:
            self.state = ProjectionState.RELOAD_FAILED
        else:
            self.state = ProjectionState.STALE
