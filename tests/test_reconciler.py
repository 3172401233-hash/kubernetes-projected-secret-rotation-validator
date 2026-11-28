import unittest

from projected_secret.models import (
    MountRecord,
    PodReadState,
    ReloadEvent,
    SecretVersion,
    TemplateRule,
    VolumeLink,
)
from projected_secret.reconciler import Reconciler
from projected_secret.statemachine import ProjectionState

MOUNT = "/var/run/secrets/tokens"


def secret(version, token, created_at, deleted=False):
    return SecretVersion(
        name="api-token",
        version=version,
        data={"token": token},
        created_at=created_at,
        deleted=deleted,
    )


def link(pod, container, target, retained=()):
    return VolumeLink(pod=pod, container=container, mount_path=MOUNT,
                      data_target=target, retained=tuple(retained))


def mount(pod, container, at):
    return MountRecord(pod=pod, container=container, mount_path=MOUNT,
                       mounted_at=at)


def read(pod, container, version, at):
    return PodReadState(pod=pod, container=container, mount_path=MOUNT,
                        last_read_version=version, last_read_at=at)


def reload_event(pod, container, version, success, at):
    return ReloadEvent(pod=pod, container=container, mount_path=MOUNT,
                       version=version, success=success, at=at)


def rule():
    return TemplateRule(name="token-projection", secret_name="api-token",
                        keys=("token",), reload_required=True,
                        retain_versions=1)


class HappyPathTest(unittest.TestCase):
    def test_current_pod_not_stale(self):
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0), secret("v2", "new", 2.0)],
            volume_links=[link("pod-a", "app", "v2", retained=("v1",))],
            mounts=[mount("pod-a", "app", 1.0)],
            pod_reads=[read("pod-a", "app", "v2", 3.0)],
            template_rules=[rule()],
            reload_events=[],
        )
        report = r.reconcile()
        cred = report.visible[("pod-a", "app", MOUNT)]
        self.assertEqual("v2", cred.version)
        self.assertEqual({"token": "new"}, cred.data)
        self.assertEqual(ProjectionState.CURRENT, cred.state)
        self.assertEqual([], report.stale_pods)


class MultiContainerMountTest(unittest.TestCase):
    def test_partial_container_reload_marks_only_stale_container(self):
        # 同一 Pod 两个容器挂载同一投影卷;kubelet 已切换 symlink 到 v2,
        # 只有 sidecar 重载了,主容器仍缓存 v1。
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0), secret("v2", "new", 2.0)],
            volume_links=[
                link("pod-a", "app", "v2", retained=("v1",)),
                link("pod-a", "sidecar", "v2", retained=("v1",)),
            ],
            mounts=[mount("pod-a", "app", 1.0), mount("pod-a", "sidecar", 1.0)],
            pod_reads=[
                read("pod-a", "app", "v1", 1.5),
                read("pod-a", "sidecar", "v1", 1.5),
            ],
            template_rules=[rule()],
            reload_events=[reload_event("pod-a", "sidecar", "v2", True, 3.0)],
        )
        report = r.reconcile()

        app = report.visible[("pod-a", "app", MOUNT)]
        sidecar = report.visible[("pod-a", "sidecar", MOUNT)]
        self.assertEqual("v1", app.version)
        self.assertEqual({"token": "old"}, app.data)
        self.assertEqual(ProjectionState.STALE, app.state)
        self.assertEqual("v2", sidecar.version)
        self.assertEqual(ProjectionState.CURRENT, sidecar.state)

        self.assertEqual(1, len(report.stale_pods))
        stale = report.stale_pods[0]
        self.assertEqual("pod-a", stale.pod)
        self.assertEqual("app", stale.container)
        self.assertEqual("v1", stale.visible_version)
        self.assertEqual("v2", stale.expected_version)

    def test_two_pods_independent_visibility(self):
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0), secret("v2", "new", 2.0)],
            volume_links=[
                link("pod-a", "app", "v2"),
                link("pod-b", "app", "v2"),
            ],
            mounts=[mount("pod-a", "app", 1.0), mount("pod-b", "app", 1.0)],
            pod_reads=[
                read("pod-a", "app", "v1", 1.5),
                read("pod-b", "app", "v2", 2.5),
            ],
            template_rules=[rule()],
            reload_events=[],
        )
        report = r.reconcile()
        self.assertEqual("v1",
                         report.visible[("pod-a", "app", MOUNT)].version)
        self.assertEqual("v2",
                         report.visible[("pod-b", "app", MOUNT)].version)
        self.assertEqual(["pod-a"], [s.pod for s in report.stale_pods])


class SecretDeletionTest(unittest.TestCase):
    def test_deleted_secret_pods_keep_cached_token(self):
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0, deleted=True)],
            volume_links=[link("pod-a", "app", None)],
            mounts=[mount("pod-a", "app", 1.0)],
            pod_reads=[read("pod-a", "app", "v1", 1.5)],
            template_rules=[rule()],
            reload_events=[],
        )
        report = r.reconcile()
        cred = report.visible[("pod-a", "app", MOUNT)]
        self.assertEqual(ProjectionState.ORPHANED, cred.state)
        self.assertEqual("v1", cred.version)
        self.assertEqual({"token": "old"}, cred.data)
        self.assertTrue(cred.cached_only)
        # 没有存活版本,缓存 Pod 即为旧凭据 Pod
        self.assertEqual(1, len(report.stale_pods))
        self.assertIsNone(report.stale_pods[0].expected_version)

    def test_deleted_secret_still_visible_via_retained_dir(self):
        # kubelet 尚未清理,`..data` 仍指向已删除版本
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0, deleted=True)],
            volume_links=[link("pod-a", "app", "v1", retained=("v1",))],
            mounts=[mount("pod-a", "app", 1.0)],
            pod_reads=[read("pod-a", "app", "v1", 1.5)],
            template_rules=[rule()],
            reload_events=[],
        )
        report = r.reconcile()
        cred = report.visible[("pod-a", "app", MOUNT)]
        self.assertEqual(ProjectionState.ORPHANED, cred.state)
        self.assertEqual("v1", cred.version)


class ReloadFailureTest(unittest.TestCase):
    def test_failed_reload_keeps_old_credential(self):
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0), secret("v2", "new", 2.0)],
            volume_links=[link("pod-a", "app", "v2", retained=("v1",))],
            mounts=[mount("pod-a", "app", 1.0)],
            pod_reads=[read("pod-a", "app", "v1", 1.5)],
            template_rules=[rule()],
            reload_events=[reload_event("pod-a", "app", "v2", False, 3.0)],
        )
        report = r.reconcile()
        cred = report.visible[("pod-a", "app", MOUNT)]
        self.assertEqual(ProjectionState.RELOAD_FAILED, cred.state)
        self.assertEqual("v1", cred.version)
        self.assertEqual({"token": "old"}, cred.data)
        self.assertEqual(["pod-a"], [s.pod for s in report.stale_pods])

    def test_retry_after_failure_converges(self):
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0), secret("v2", "new", 2.0)],
            volume_links=[link("pod-a", "app", "v2", retained=("v1",))],
            mounts=[mount("pod-a", "app", 1.0)],
            pod_reads=[read("pod-a", "app", "v1", 1.5)],
            template_rules=[rule()],
            reload_events=[
                reload_event("pod-a", "app", "v2", False, 3.0),
                reload_event("pod-a", "app", "v2", True, 4.0),
            ],
        )
        report = r.reconcile()
        cred = report.visible[("pod-a", "app", MOUNT)]
        self.assertEqual(ProjectionState.CURRENT, cred.state)
        self.assertEqual([], report.stale_pods)


class RefreshOrderTest(unittest.TestCase):
    def test_oldest_cache_refreshed_first(self):
        r = Reconciler(
            secrets=[secret("v1", "old", 1.0), secret("v2", "new", 2.0)],
            volume_links=[
                link("pod-b", "app", "v2"),
                link("pod-a", "app", "v2"),
                link("pod-c", "app", "v2"),
            ],
            mounts=[
                mount("pod-a", "app", 1.0),
                mount("pod-b", "app", 0.5),
                mount("pod-c", "app", 2.0),
            ],
            pod_reads=[
                read("pod-a", "app", "v1", 5.0),
                read("pod-b", "app", "v1", 3.0),
                read("pod-c", "app", "v1", 4.0),
            ],
            template_rules=[rule()],
            reload_events=[],
        )
        report = r.reconcile()
        self.assertEqual(["pod-b", "pod-c", "pod-a"],
                         [s.pod for s in report.refresh_order])


class RollbackBoundaryTest(unittest.TestCase):
    def test_boundary_tracks_retained_version_dirs(self):
        r = Reconciler(
            secrets=[
                secret("v1", "t1", 1.0),
                secret("v2", "t2", 2.0),
                secret("v3", "t3", 3.0),
            ],
            volume_links=[link("pod-a", "app", "v3", retained=("v2",))],
            mounts=[mount("pod-a", "app", 1.0)],
            pod_reads=[read("pod-a", "app", "v3", 3.5)],
            template_rules=[rule()],
            reload_events=[],
        )
        report = r.reconcile()
        boundary = report.rollback_boundary
        self.assertEqual(("v2", "v3"), boundary.restorable_versions)
        self.assertEqual("v2", boundary.oldest_restorable)
        self.assertEqual(("v1",), boundary.unrecoverable_versions)

    def test_nothing_restorable_after_cleanup_and_delete(self):
        r = Reconciler(
            secrets=[secret("v1", "t1", 1.0, deleted=True)],
            volume_links=[link("pod-a", "app", None)],
            mounts=[mount("pod-a", "app", 1.0)],
            pod_reads=[read("pod-a", "app", "v1", 1.5)],
            template_rules=[rule()],
            reload_events=[],
        )
        report = r.reconcile()
        boundary = report.rollback_boundary
        self.assertEqual((), boundary.restorable_versions)
        self.assertIsNone(boundary.oldest_restorable)
        self.assertEqual(("v1",), boundary.unrecoverable_versions)


if __name__ == "__main__":
    unittest.main()
