# kubernetes-projected-secret-rotation-validator
验证投影 Secret 轮换、Pod 挂载和应用重载

## 这是什么

一个**离线**的投影 Secret 轮换校验器(Python 3.8.2)。它模拟 kubelet
投影卷(projected volume)的轮换语义,根据一份输入快照对账出每个
Pod/容器当前**实际可见**的凭据版本,回答:"Secret 更新后,kubelet
已刷新投影卷,但哪些 Pod 的应用还没重新读取,仍在用旧 token?"

## 不连接 Kubernetes

本项目**不连接 Kubernetes API Server**,不使用 `kubeconfig`、不发起
任何网络请求、不依赖 `kubectl` 或 `kubernetes` 客户端库。所有输入
(Secret 版本、卷 symlink 状态、挂载时间、Pod 读取状态、模板规则、
应用重载事件)都以普通 Python 数据结构传入,输出仅为内存中的对账
报告。它适合在 CI 中回放线上采集的快照,或验证轮换策略设计。

## 模型

- `SecretVersion`:Secret 的某个资源版本;`deleted=True` 表示删除前
  的最后已知版本。
- `VolumeLink`:某容器挂载点的 `..data` symlink 指向(`data_target`)
  及仍保留在磁盘上的历史版本目录(`retained`)。
- `MountRecord` / `PodReadState`:挂载时间、应用最近读取的版本与时间。
- `TemplateRule`:投影模板规则(键集合、是否必须重载、保留版本数)。
- `ReloadEvent`:应用重载事件,`success=False` 表示重载失败。

## 状态机

每个 `(pod, container, mount_path)` 一个状态机
(`projected_secret/statemachine.py`):

```
PENDING --mount--> CURRENT --switch_symlink--> STALE --reload ok--> CURRENT
                    |                            |
                    |                            +--reload fail--> RELOAD_FAILED
                    +--secret_deleted--> ORPHANED (应用持有缓存凭据)
```

symlink 切换是原子的:读者只看到旧版本目录或新版本目录,没有中间态;
切换后应用缓存立即过期,直到一次成功的重载。

## 对账器输出

`Reconciler(...).reconcile()` 返回 `ReconcileReport`:

- `visible`:每个挂载点的 `VisibleCredential`(可见版本、数据、状态、
  是否仅靠缓存存活)。
- `stale_pods`:可见版本 != 最新存活版本的旧凭据 Pod/容器。
- `refresh_order`:建议的刷新顺序——缓存最旧的优先,其次按挂载时间,
  再按名称保证确定性。
- `rollback_boundary`:回滚边界。只有仍保留在磁盘版本目录
  (`retained` + 当前 `..data`)中的版本可回滚;`oldest_restorable`
  是可回滚到的最旧版本,更早的版本列入 `unrecoverable_versions`。

## 运行测试

```bash
python -m unittest
```

测试覆盖:symlink 原子切换、多容器挂载的部分读取、Secret 删除
(缓存 token 保留 / 保留目录仍可见)、应用重载失败与重试收敛、
刷新顺序、旧版本保留与回滚边界。
