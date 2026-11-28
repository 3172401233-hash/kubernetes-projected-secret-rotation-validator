"""输入快照的数据模型(Python 3.8.2 兼容)。

所有时间字段使用单调可比较的浮点时间戳(例如 time.time() 的采样值),
只用于排序,不依赖真实时钟。
"""

from dataclasses import dataclass
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class SecretVersion:
    """一个 Secret 的某个资源版本。

    deleted=True 表示该版本是删除前的最后一个已知版本(数据保留为
    最后已知内容,用于解释 Pod 缓存的凭据)。
    """

    name: str
    version: str
    data: Dict[str, str]
    created_at: float
    deleted: bool = False


@dataclass(frozen=True)
class VolumeLink:
    """kubelet 投影卷在某容器挂载点的 symlink 状态。

    data_target 是 `..data` 符号链接当前指向的版本目录(用 Secret 版本号
    表示);为 None 表示挂载点为空(Secret 被删除且 kubelet 已清空)。
    retained 是仍保留在磁盘上的历史版本目录,kubelet 在下一次同步前
    不会清理它们,这决定了可回滚的边界。
    """

    pod: str
    container: str
    mount_path: str
    data_target: Optional[str]
    retained: Tuple[str, ...] = ()


@dataclass(frozen=True)
class MountRecord:
    """卷挂载记录,挂载时间用于刷新顺序排序。"""

    pod: str
    container: str
    mount_path: str
    mounted_at: float


@dataclass(frozen=True)
class PodReadState:
    """应用最近一次从挂载点读取凭据的状态。"""

    pod: str
    container: str
    mount_path: str
    last_read_version: Optional[str]
    last_read_at: float


@dataclass(frozen=True)
class TemplateRule:
    """投影模板规则(对应 pod spec 中 volume 的 projected sources)。

    reload_required=True 表示应用不会监听文件变化,必须显式 reload
    才能看到新版本;retain_versions 是 kubelet 保留的旧版本目录数量。
    """

    name: str
    secret_name: str
    keys: Tuple[str, ...]
    optional: bool = False
    reload_required: bool = True
    retain_versions: int = 1


@dataclass(frozen=True)
class ReloadEvent:
    """一次应用重载事件。success=False 表示应用重载失败,
    此时应用继续持有旧凭据。"""

    pod: str
    container: str
    mount_path: str
    version: str
    success: bool
    at: float
