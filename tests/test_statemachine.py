import unittest

from projected_secret.statemachine import (
    ProjectionState,
    ProjectionStateMachine,
)


def make_machine():
    return ProjectionStateMachine("pod-a", "app", "/var/run/secrets/tokens")


class SymlinkSwitchTest(unittest.TestCase):
    def test_atomic_switch_makes_cache_stale_until_reload(self):
        m = make_machine()
        m.mount("v1")
        self.assertEqual(ProjectionState.CURRENT, m.state)

        m.switch_symlink("v2")
        self.assertEqual(ProjectionState.STALE, m.state)
        self.assertEqual("v2", m.projected_version)
        self.assertEqual("v1", m.visible_version)

        m.record_reload("v2", success=True)
        self.assertEqual(ProjectionState.CURRENT, m.state)
        self.assertEqual("v2", m.visible_version)

    def test_switch_is_atomic_no_intermediate_state(self):
        m = make_machine()
        m.mount("v1")
        m.switch_symlink("v2")
        # 切换后投影版本直接是 v2,不存在半更新目录
        self.assertEqual("v2", m.projected_version)


class ReloadFailureTest(unittest.TestCase):
    def test_failed_reload_latches_until_success(self):
        m = make_machine()
        m.mount("v1")
        m.switch_symlink("v2")
        m.record_reload("v2", success=False)
        self.assertEqual(ProjectionState.RELOAD_FAILED, m.state)
        self.assertEqual("v1", m.visible_version)

        m.record_reload("v2", success=True)
        self.assertEqual(ProjectionState.CURRENT, m.state)

    def test_new_switch_clears_failure_latch(self):
        m = make_machine()
        m.mount("v1")
        m.switch_symlink("v2")
        m.record_reload("v2", success=False)
        m.switch_symlink("v3")
        self.assertEqual(ProjectionState.STALE, m.state)


class SecretDeletionTest(unittest.TestCase):
    def test_deleted_secret_orphans_cached_credential(self):
        m = make_machine()
        m.mount("v1")
        m.secret_deleted()
        self.assertEqual(ProjectionState.ORPHANED, m.state)
        self.assertIsNone(m.projected_version)
        self.assertEqual("v1", m.visible_version)

    def test_delete_before_any_read_is_pending(self):
        m = make_machine()
        m.secret_deleted()
        self.assertEqual(ProjectionState.PENDING, m.state)


class UnmountTest(unittest.TestCase):
    def test_unmount_clears_everything(self):
        m = make_machine()
        m.mount("v1")
        m.unmount()
        self.assertEqual(ProjectionState.UNMOUNTED, m.state)
        self.assertIsNone(m.visible_version)


if __name__ == "__main__":
    unittest.main()
